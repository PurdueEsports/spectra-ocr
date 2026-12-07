"""Read an observer recording, capture device, or Windows desktop and emit JSON lines."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import ctypes as C
from ctypes.util import find_library
import json
import os
from pathlib import Path
import re
import signal
import sys
import time

import cv2
import numpy as np

from agent_select import PortraitCache, PortraitMatcher
from extract_broadcast_frame import (FORMATS, PURDUE_CLOCK_1440P, REFERENCE, carrier_icon, extract, match_icon,
                                     red_icon, spike_mask, template_masks)
import project
from windows_capture import DesktopCapture, dxcam_module


class PersistentOCR:
    """Own one libtesseract engine for the life of the reader."""

    def __init__(self, library, tessdata, language):
        if sys.platform == "win32":
            if not library:
                raise RuntimeError("On Windows, supply --tesseract-library with the path to the Tesseract DLL")
            dll = Path(library).resolve(strict=True)
            with os.add_dll_directory(str(dll.parent)):
                self.lib = C.CDLL(str(dll))
        else:
            self.lib = C.CDLL(library or find_library("tesseract") or "libtesseract.so")
        signatures = {
            "Create": (C.c_void_p, []),
            "Init3": (C.c_int, [C.c_void_p, C.c_char_p, C.c_char_p]),
            "SetPageSegMode": (None, [C.c_void_p, C.c_int]),
            "SetVariable": (C.c_int, [C.c_void_p, C.c_char_p, C.c_char_p]),
            "SetImage": (None, [C.c_void_p, C.c_void_p] + [C.c_int] * 4),
            "GetUTF8Text": (C.c_void_p, [C.c_void_p]),
            "MeanTextConf": (C.c_int, [C.c_void_p]),
            "Clear": (None, [C.c_void_p]),
            "Delete": (None, [C.c_void_p]),
        }
        for name, (result, args) in signatures.items():
            function = getattr(self.lib, "TessBaseAPI" + name)
            function.restype, function.argtypes = result, args
            setattr(self, name, function)
        self.lib.TessDeleteText.argtypes = [C.c_void_p]
        self.lib.TessDeleteText.restype = None
        self.handle = self.Create()
        if self.Init3(self.handle, str(tessdata).encode() if tessdata else None, language.encode()):
            self.close()
            raise RuntimeError("Tesseract could not load the requested language data")
        self.cache = {}
        self.scores = {}
        self.calls = 0
        self.cache_hits = 0

    def close(self):
        if self.handle:
            self.Delete(self.handle)
            self.handle = None

    @staticmethod
    def prepare(gray, threshold, thicken=0):
        ink = (gray >= threshold).astype(np.uint8)
        if thicken:
            ink = cv2.dilate(ink, np.ones((thicken, thicken), np.uint8))
        image = np.where(ink, 0, 255).astype(np.uint8)
        return cv2.copyMakeBorder(image, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)

    def recognize(self, image, field, mode=7):
        self.calls += 1
        self.SetVariable(self.handle, b"tessedit_char_whitelist",
                         b"0123456789,/:READY" if field in FORMATS else b"")
        self.SetPageSegMode(self.handle, mode)
        height, width = image.shape
        self.SetImage(self.handle, image.ctypes.data, width, height, 1, image.strides[0])
        pointer = self.GetUTF8Text(self.handle)
        try:
            value = C.string_at(pointer).decode().strip() if pointer else ""
            confidence = self.MeanTextConf(self.handle)
        finally:
            if pointer:
                self.lib.TessDeleteText(pointer)
            self.Clear(self.handle)
        if field in FORMATS:
            value = re.sub(r"[\s,]", "", value).upper()
            if not re.fullmatch(FORMATS[field], value):
                value = ""
        return value, confidence

    def resolve_score(self, side, hud, board):
        previous = self.scores.get(side)
        candidate = hud["value"]
        if candidate is None or hud["review"]:
            candidate = board["value"] if not board["review"] else None
        if candidate is not None and (previous is None or previous <= candidate <= previous + 1):
            source = "hud" if candidate == hud["value"] and not hud["review"] else "scoreboard"
            self.scores[side] = candidate
            return dict(hud if source == "hud" else board, source=source)
        return {"value": previous, "source": "last_confirmed" if previous is not None else None,
                "review": True, "hud_candidate": hud["value"], "board_candidate": board["value"]}

    def read(self, key, crop, field):
        if key in ("kill_victim", "kill_attacker"):
            # Kill-feed names are white on a red or teal banner. Teal converts
            # to gray ~154, above the 145 name threshold, so the whole banner
            # read as ink and defender names never resolved. The darkest
            # channel keeps white text near 255 and either banner below ~100.
            gray = crop.min(axis=2)
        else:
            gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        if field == "hud_score":
            # Tesseract misses the thin top-HUD score strokes, notably a lone
            # 0 and 11, at any threshold. Thickened 3x glyphs read reliably in
            # single-line mode, and 205 sits below the dimmest glyphs measured.
            gray = cv2.resize(gray, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            primary = self.prepare(gray, 205, thicken=5)
            secondary = self.prepare(gray, 220, thicken=5)
            fallback = self.prepare(gray, 190, thicken=5)
            modes = (7, 7, 7)
        else:
            gray = cv2.resize(gray, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
            primary = self.prepare(gray, 220 if field == "clock" else 145)
            secondary = self.prepare(gray, 150 if field == "clock" else 130)
            fallback = self.prepare(gray, 235 if field == "clock" else 165)
            modes = (7, 7, 8)
        # Include a second threshold in the cache key so dim glyph changes
        # that are absent from the primary mask still invalidate the cache.
        fingerprint = (primary.shape, primary.tobytes(), secondary.tobytes())
        cached = self.cache.get(key)
        if cached is not None and cached[0] == fingerprint:
            self.cache_hits += 1
            return cached[1]
        value, confidence = self.recognize(primary, field, modes[0])
        readings = [value] if value else []
        if not value or confidence < 80:
            for image, mode in ((secondary, modes[1]), (fallback, modes[2])):
                candidate, _ = self.recognize(image, field, mode)
                if candidate:
                    readings.append(candidate)
        votes = Counter(readings)
        value, agreement = votes.most_common(1)[0] if votes else (None, 0)
        result = {
            "value": int(value) if value and value.isdecimal() and field in FORMATS else value,
            "votes": dict(votes),
            "review": not value or len(votes) > 1 or (confidence < 80 and agreement < 2),
        }
        self.cache[key] = fingerprint, result
        return result


class FastEvents:
    def __init__(self, spike_path, weapons, layout="broadcast"):
        self.spike = spike_mask(spike_path)
        self.weapons = weapons
        self.feed_weapons = {name: cv2.flip(mask, 1) for name, mask in weapons.items()}
        self.spike_seen = 0
        self.spike_missing = 0
        self.planted = False
        self.last_spike_seen = None
        self.previous_feed = []
        self.layout = layout
        self.feed_tracks = []
        self.frame_index = 0

    red = staticmethod(red_icon)

    @staticmethod
    def feed_rows(frame):
        # Normalize to 1080p only for event geometry. OCR uses native crops.
        height, width = frame.shape[:2]
        x0, y0 = round(width * .72), round(height * .075)
        region = cv2.resize(frame[y0:round(height * .36), x0:], (538, 308))
        b, g, r = cv2.split(region.astype(np.int16))
        red = ((r - g > 24) & (r - b > 18) & (r > 110)).astype(np.uint8)
        teal = ((g - r > 20) & (b - r > 10) & (g > 95)).astype(np.uint8)
        kernel = np.ones((3, 9), np.uint8)
        boxes = []
        for color in (red, teal):
            clean = cv2.morphologyEx(color, cv2.MORPH_CLOSE, kernel)
            _, _, stats, _ = cv2.connectedComponentsWithStats(clean)
            boxes.append([tuple(item[:4]) for item in stats[1:]
                          if 20 <= item[2] <= 260 and 7 <= item[3] <= 55 and item[4] >= 95])
        rows = []
        for rx, ry, rw, rh in boxes[0]:
            for gx, gy, gw, gh in boxes[1]:
                if abs((ry + rh / 2) - (gy + gh / 2)) > 8:
                    continue
                if min(abs(rx - gx - gw), abs(gx - rx - rw)) > 35:
                    continue
                left, right = min(rx, gx), max(rx + rw, gx + gw)
                top, bottom = min(ry, gy), max(ry + rh, gy + gh)
                if right < 395 or not 120 <= right - left <= 475 or bottom - top > 55:
                    continue
                rows.append((left, top, right, bottom))
        kept = []
        for box in sorted(rows, key=lambda box: (box[1], -box[2] + box[0])):
            if any(abs(earlier[1] - box[1]) < 12 for earlier in kept):
                continue
            kept.append(box)
        return region, kept[:5]

    def scan_purdue_feed(self, frame):
        # The feed is right-aligned. Look for the colored team transition
        # in each banner rather than flood-filling into the scenery.
        height, width = frame.shape[:2]
        area = frame[round(90 * height / 1080):round(300 * height / 1080),
                     round(1400 * width / 1920):round(1906 * width / 1920)]
        area = cv2.resize(area, (506, 210))
        self.frame_index += 1
        self.feed_tracks = [track for track in self.feed_tracks
                            if self.frame_index - track["last"] <= 60]
        events = []
        matched = set()
        for index in range(5):
            center = 25 + 39 * index
            row = area[center - 14:center + 15]
            b, g, r = cv2.split(row.astype(np.int16))
            red = ((r - g > 26) & (r - b > 16) & (r > 115)).mean(axis=0)
            teal = ((g - r > 14) & (b - r > 7) & (g > 105)).mean(axis=0)
            pairs = [(teal, red), (red, teal)]
            transitions = []
            for direction, (left, right) in enumerate(pairs):
                positions = np.arange(145, 433)
                left_near = np.convolve(left, np.ones(12) / 12, mode="same")
                right_near = np.convolve(right, np.ones(12) / 12, mode="same")
                left_coverage = left_near[positions - 10]
                right_coverage = right_near[positions + 10]
                contrast = left_coverage + right_coverage - left_near[positions + 10] - right_near[positions - 10]
                # The victim colour must reach the portrait end of the banner.
                # Teal victim halves fade to dark beside the portrait, so a
                # single column at 450 rejected most red-killer rows.
                valid = (left_coverage > .48) & (right_coverage > .48) & (right_near[395:456].max() > .27)
                if valid.any():
                    best = int(np.argmax(np.where(valid, contrast, -1)))
                    transitions.append((float(contrast[best]), int(positions[best]), direction))
            if not transitions:
                continue
            quality, split, direction = max(transitions)
            if quality < .65:
                continue
            # The name stays at the same horizontal position when a row
            # slides upward. Compare right-aligned text masks across slots.
            name = row[:, split + 5:462].min(axis=2) > 192
            if name.shape[1] < 12 or name.sum() < 12:
                continue
            fingerprint = np.zeros((21, 178), dtype=np.uint8)
            text_right = min(178, name.shape[1])
            fingerprint[:, -text_right:] = name[4:25, -text_right:]

            def similarity(track):
                if abs(track["split"] - split) > 8:
                    return 0
                other = track["fingerprint"]
                kernel = np.ones((3, 3), np.uint8)
                overlap = min(np.count_nonzero(fingerprint & cv2.dilate(other, kernel)),
                              np.count_nonzero(other & cv2.dilate(fingerprint, kernel)))
                return overlap / max(1, min(np.count_nonzero(fingerprint), np.count_nonzero(other)))

            candidates = [(similarity(track), i, track)
                          for i, track in enumerate(self.feed_tracks)
                          if i not in matched and track["direction"] == direction]
            best = max(candidates, default=(0, -1, None), key=lambda result: result[0])
            if best[0] >= .52:
                _, track_index, track = best
                track["hits"] = track["hits"] + 1 if track["last"] == self.frame_index - 1 else 1
                track["last"] = self.frame_index
                if quality > track["quality"]:
                    track.update(fingerprint=fingerprint, quality=quality, split=split)
                matched.add(track_index)
            else:
                track = {"fingerprint": fingerprint, "direction": direction, "quality": quality, "split": split,
                         "last": self.frame_index, "hits": 1, "emitted": False}
                self.feed_tracks.append(track)
                matched.add(len(self.feed_tracks) - 1)
            if track["emitted"] or track["hits"] < 4:
                continue
            white = row[:, max(0, split - 165):split - 4].min(axis=2) > 208
            weapon = match_icon(white, self.feed_weapons, range(56, 148, 2), minimum=.68, margin=.035, locate=True)
            weapon_box = weapon.pop("box", None)
            if not weapon["candidates"] or weapon["candidates"][0]["similarity"] < .60:
                continue
            track["emitted"] = True
            event = {"type": "kill_feed_candidate", "slot": index + 1,
                     "killer_color": "teal" if direction == 0 else "red",
                     "victim_crop_1080p": [1400 + split + 8, 90 + center - 9, 1849, 90 + center + 10],
                     "weapon": weapon}
            weapon_left = 1400 + max(0, split - 165) + (weapon_box[0] if weapon_box else 0)
            attacker_right = weapon_left - 6
            strip_left = 1050
            if attacker_right - strip_left >= 20:
                strip = cv2.resize(
                    frame[max(0, round((90 + center - 14) * height / 1080)):min(height, round((90 + center + 15) * height / 1080)),
                          max(0, round(strip_left * width / 1920)):min(width, round(weapon_left * width / 1920))],
                    (weapon_left - strip_left, 29),
                )
                sb, sg, sr = cv2.split(strip.astype(np.int16))
                killer = (((sg - sr > 14) & (sb - sr > 7) & (sg > 105)) if direction == 0
                          else ((sr - sg > 26) & (sr - sb > 16) & (sr > 115))).mean(axis=0)
                killer_near = np.convolve(killer, np.ones(12) / 12, mode="same")
                rel_right = attacker_right - strip_left
                span_left = rel_right
                floor_left = max(0, rel_right - 220)
                while span_left > floor_left and killer_near[span_left - 1] > .27:
                    span_left -= 1
                if rel_right - span_left >= 12:
                    glyph_cols = ((strip[5:24, span_left:rel_right].min(axis=2) > 175).sum(axis=0) >= 1) & (
                        killer_near[span_left:rel_right] > .27
                    )
                    closed = cv2.morphologyEx(
                        glyph_cols.astype(np.uint8)[None, :], cv2.MORPH_CLOSE, np.ones((1, 18), np.uint8)
                    )[0] > 0
                    edges = np.flatnonzero(np.diff(np.r_[False, closed, False]))
                    if len(edges) >= 2:
                        run_start, run_end = int(edges[-2]), int(edges[-1])
                        crop_left = strip_left + span_left + max(0, run_start - 8)
                        crop_right = strip_left + span_left + min(rel_right - span_left, run_end + 6)
                        if crop_right - crop_left >= 12:
                            event["attacker_crop_1080p"] = [crop_left, 90 + center - 9, crop_right, 90 + center + 10]
            events.append(event)
        return events

    def scan(self, frame, timestamp=None):
        height, width = frame.shape[:2]
        timer = frame[:round(height * .10), round(width * .455):round(width * .545)]
        scale = 1920 / width
        timer = cv2.resize(timer, None, fx=scale, fy=scale)
        spike = match_icon(self.red(timer), {"spike": self.spike}, range(30, 104, 2), minimum=.60)
        events = []
        if spike["value"]:
            self.spike_seen += 1
            self.spike_missing = 0
            self.last_spike_seen = timestamp
            if self.spike_seen >= 2 and not self.planted:
                events.append({"type": "spike_planted", "similarity": spike["candidates"][0]["similarity"]})
                self.planted = True
        else:
            self.spike_seen = 0
            self.spike_missing += 1
            timed_out = (timestamp is not None and self.last_spike_seen is not None
                         and timestamp - self.last_spike_seen >= 2.0)
            if (timed_out or timestamp is None and self.spike_missing >= 120) and self.planted:
                self.planted = False
                events.append({"type": "planted_indicator_cleared"})

        if self.layout == "purdue":
            return events + self.scan_purdue_feed(frame)
        region, rows = self.feed_rows(frame)
        current = []
        unmatched = list(self.previous_feed)
        for left, top, right, bottom in rows:
            row = region[top:bottom, left:right]
            fingerprint = cv2.resize(row.min(axis=2), (80, 12)).astype(np.float32)
            current.append(fingerprint)
            match = next((i for i, old in enumerate(unmatched)
                          if np.mean(cv2.absdiff(old, fingerprint)) < 18), None)
            if match is not None:
                unmatched.pop(match)
                continue
            center = (right - left) // 2
            white = row[:, max(0, center - 52):center + 52].min(axis=2) > 200
            weapon = match_icon(white, self.weapons, range(13, 66, 2), minimum=.62, margin=.04)
            if weapon["candidates"] and weapon["candidates"][0]["similarity"] >= .55:
                events.append({"type": "kill_feed_candidate", "weapon": weapon})
        self.previous_feed = current
        return events



class HudHealthBars:
    """Measure visible bar fill in the standard observer HUD at fixed slots."""

    CENTERS = ((467, 534, 601, 667, 733), (1189, 1256, 1323, 1390, 1457))
    # The bar spans y 76-81 at 1080p. scan() resamples y 72-94 into 22 rows.
    TOP, BOTTOM = 72, 94
    # Remaining HP is white (about 250) or red when low. Lost HP leaves a light
    # grey track (about 209) to the right, so white must clear this threshold.
    WHITE = 225
    # Full white fills measure 35-38 px (calibrated on full-HP frames), so
    # 36 px counts as 100% when no track is visible.
    FULL_WIDTH = 36

    def __init__(self):
        self.next_read = 0.0
        self.previous = [None] * 10
        self.pending = None

    @staticmethod
    def fill(band, x):
        # Compare the thin HUD stroke with the scene immediately below it.
        # Do not infer death from a missing or unreadable stroke.
        strip = band[4:10, x - 23:x + 23].astype(np.int16)
        background = band[14:19, x - 23:x + 23].astype(np.int16)
        b, g, r = cv2.split(strip)
        low, high = strip.min(axis=2), strip.max(axis=2)
        grey = high - low < 55
        white = (low > HudHealthBars.WHITE) & grey
        light = (low > 175) & grey
        critical = (r > 115) & (r - g > 44) & (r - b > 40)
        white_edges = strip.mean(axis=(0, 2)) - background.mean(axis=(0, 2)) > 20
        red_edges = ((r - g).mean(axis=0)
                     - (background[:, :, 2] - background[:, :, 1]).mean(axis=0) > 20)
        fill = ((white.sum(axis=0) >= 3) & white_edges
                | (critical.sum(axis=0) >= 3) & red_edges)
        bar = fill | (light.sum(axis=0) >= 3) & white_edges

        def runs(mask):
            edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
            # A genuine bar begins near the left edge of the slot.
            return [(left, right) for left, right in zip(edges[::2], edges[1::2])
                    if left <= 11 and right - left >= 3]

        fills = runs(fill)
        if not fills:
            return None
        left, right = max(fills, key=lambda run: run[1] - run[0])
        width = right - left
        # Measure against the whole bar when the grey track shows after the fill.
        track = [run for run in runs(bar) if run[0] <= left and run[1] >= right]
        full = track[0][1] - track[0][0] if track and track[0][1] - right >= 3 else None
        fraction = width / full if full else width / HudHealthBars.FULL_WIDTH
        return min(1.0, round(fraction * 10) / 10)

    def scan(self, frame, timestamp):
        if timestamp + 1e-8 < self.next_read:
            return None
        self.next_read = timestamp + .1
        height, width = frame.shape[:2]
        if width / height < 1.74 or width / height > 1.81:
            return None
        sx, sy = width / 1920, height / 1080
        # Only resample the thin band needed by the detector.
        band = frame[round(self.TOP * sy):round(self.BOTTOM * sy)]
        normalized = cv2.resize(band, (1920, self.BOTTOM - self.TOP))
        estimate = [self.fill(normalized, x) for side in self.CENTERS for x in side]
        if self.pending is None:
            self.pending = estimate
            return None
        stable = [value if value == pending else previous
                  for value, pending, previous in zip(estimate, self.pending, self.previous)]
        self.pending = estimate
        if stable == self.previous:
            return None
        self.previous = stable
        return {"type": "approximate_health", "source": "observer_hud_bar",
                "left": stable[:5], "right": stable[5:]}


class RoundWinDetector:
    """Confirm a one-point increase against an established top-HUD score."""

    # Any other change (a jump, a drop, or both sides moving) is impossible in
    # play and must hold this long. A 5 misread as 9 for a few frames once
    # published 4 -> 9, and the overlay, which never lowers a score, then
    # rejected every later round win. Seeks and reader restarts still resync.
    JUMP_HOLD = 2.0

    def __init__(self, ocr, interval=.05):
        self.ocr = ocr
        self.interval = interval
        self.next_read = 0.0
        self.score = None
        self.pending = None
        self.hits = 0
        # Latest readable score and when it first appeared. Unreadable reads
        # don't restart it; a different readable score does.
        self.seen = None
        self.seen_since = 0.0

    def scan(self, frame, timestamp):
        if timestamp + 1e-8 < self.next_read:
            return None
        self.next_read = timestamp + self.interval
        height, width = frame.shape[:2]
        sx, sy = width / 1920, height / 1080

        def read(side, x):
            crop = frame[round(30 * sy):round(69 * sy), round((x - 16) * sx):round((x + 17) * sx)]
            return self.ocr.read(side, crop, "hud_score")

        readings = (read("left", 827), read("right", 1101))
        if any(r["review"] or not isinstance(r["value"], int) for r in readings):
            self.pending, self.hits = None, 0
            return None
        candidate = tuple(r["value"] for r in readings)
        if self.seen != candidate:
            self.seen, self.seen_since = candidate, timestamp
        if self.pending == candidate:
            self.hits += 1
        else:
            self.pending, self.hits = candidate, 1
        if self.hits < 3:
            return None
        previous = self.score
        if previous == candidate:
            return None
        delta = tuple(current - old for current, old in zip(candidate, previous)) if previous else ()
        if previous and delta not in ((1, 0), (0, 1)) and timestamp - self.seen_since < self.JUMP_HOLD:
            return None
        self.score = candidate
        if delta not in ((1, 0), (0, 1)):
            # Publish a stable baseline after startup or a score jump. It
            # can bring a resumed overlay up to date without inventing a winner.
            return {"type": "hud_score", "score": list(candidate)}
        return {"type": "round_won", "source": "hud_score",
                "winner_display_side": "left" if delta[0] else "right",
                "previous_score": list(previous), "score": list(candidate),
                "completed_round": sum(candidate)}


class SpikeCarrierDetector:
    """Confirm which top-HUD slot shows the white spike-carrier icon.

    The icon sits below the carrier's portrait and health bar. It is gone
    while the spike is dropped or planted and after the carrier dies.
    """

    UNSET = object()

    def __init__(self, spike, interval=.2, confirmations=3):
        self.spike = spike
        self.interval = interval
        self.confirmations = confirmations
        self.next_read = 0.0
        self.pending = self.UNSET
        self.hits = 0
        self.confirmed = self.UNSET

    def read(self, frame):
        """The carrier's slot index (0-9), None for no carrier, or UNSET when unclear."""
        height, width = frame.shape[:2]
        # The icon spans y 93-125 at 1080p, centred on the health-bar slots.
        band = cv2.resize(frame[round(88 * height / 1080):round(132 * height / 1080)], (1920, 44))
        icons = [carrier_icon(band[:, x - 26:x + 26].min(axis=2) > 170, range(30, 44, 2), self.spike)
                 for side in HudHealthBars.CENTERS for x in side]
        if any(icon["value"] is None for icon in icons):
            return self.UNSET, icons
        carriers = [index for index, icon in enumerate(icons) if icon["value"]]
        if len(carriers) > 1:
            return self.UNSET, icons
        return (carriers[0] if carriers else None), icons

    def scan(self, frame, timestamp):
        if timestamp + 1e-8 < self.next_read:
            return None
        self.next_read = timestamp + self.interval
        state, icons = self.read(frame)
        if state is self.UNSET:
            self.pending, self.hits = self.UNSET, 0
            return None
        if state == self.pending:
            self.hits += 1
        else:
            self.pending, self.hits = state, 1
        if self.hits < self.confirmations or state == self.confirmed:
            return None
        self.confirmed = state
        if state is None:
            return {"type": "spike_carrier", "display_side": None, "slot": None}
        return {"type": "spike_carrier", "display_side": "left" if state < 5 else "right",
                "slot": state % 5 + 1, "similarity": icons[state]["similarity"]}


class HudDeathDetector:
    """Confirm which top-HUD portraits show a dead player.

    A dead player's portrait becomes a flat silhouette tinted with the team's
    side colour, so it is positive evidence of death, unlike a missing health
    bar. Portraits that are neither flat nor detailed stay unknown.
    """

    # Portraits span y 26-70 at 1080p, centred on the health-bar slots.
    TOP, BOTTOM, HALF_WIDTH = 26, 70, 22
    # Grey-level spread: dead silhouettes measure 7-9 and live portraits 39-63
    # (calibrated on 1080p and upscaled 1024x576 frames).
    DEAD_SPREAD, ALIVE_SPREAD = 16, 28

    def __init__(self, interval=.2, confirmations=3):
        self.interval = interval
        self.confirmations = confirmations
        self.next_read = 0.0
        self.pending = [None] * 10
        self.hits = [0] * 10
        self.confirmed = [None] * 10

    @classmethod
    def read(cls, frame):
        """Per slot: True alive, False dead, None unclear."""
        height, width = frame.shape[:2]
        if width / height < 1.74 or width / height > 1.81:
            return [None] * 10
        band = cv2.resize(frame[round(cls.TOP * height / 1080):round(cls.BOTTOM * height / 1080)],
                          (1920, cls.BOTTOM - cls.TOP), interpolation=cv2.INTER_AREA)
        states = []
        for side in HudHealthBars.CENTERS:
            for x in side:
                crop = band[:, x - cls.HALF_WIDTH:x + cls.HALF_WIDTH]
                spread = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).std()
                hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
                # A silhouette is bright and tinted; a black or white flat
                # frame (a fade, a menu) is not.
                tinted = 90 <= hsv[..., 2].mean() <= 220 and hsv[..., 1].mean() >= 25
                states.append(False if spread < cls.DEAD_SPREAD and tinted
                              else True if spread > cls.ALIVE_SPREAD else None)
        # A round ends before both teams are eliminated.
        if all(state is False for state in states):
            return [None] * 10
        return states

    def scan(self, frame, timestamp):
        if timestamp + 1e-8 < self.next_read:
            return None
        self.next_read = timestamp + self.interval
        changed = False
        for slot, state in enumerate(self.read(frame)):
            if state is None:
                self.pending[slot], self.hits[slot] = None, 0
                continue
            if state == self.pending[slot]:
                self.hits[slot] += 1
            else:
                self.pending[slot], self.hits[slot] = state, 1
            if self.hits[slot] >= self.confirmations and state != self.confirmed[slot]:
                self.confirmed[slot] = state
                changed = True
        if not changed:
            return None
        return {"type": "hud_alive", "left": self.confirmed[:5], "right": self.confirmed[5:]}


class HudClockDetector:
    """Publish a confirmed top-HUD clock independently of the scoreboard."""

    def __init__(self, ocr):
        self.ocr = ocr
        self.next_read = 0.0
        self.pending = None
        self.confirmed = None

    def scan(self, frame, timestamp):
        if timestamp + 1e-8 < self.next_read:
            return None
        self.next_read = timestamp + .2
        height, width = frame.shape[:2]
        left, top, right, bottom = PURDUE_CLOCK_1440P
        crop = frame[round(top * height / 1440):round(bottom * height / 1440),
                     round(left * width / 2560):round(right * width / 2560)]
        reading = self.ocr.read("round_clock", crop, "clock")
        seconds = None
        if not reading["review"] and reading["value"]:
            minutes, remainder = map(int, reading["value"].split(":"))
            candidate = minutes * 60 + remainder
            if candidate <= 105:
                seconds = candidate
        stable = seconds == self.pending
        self.pending = seconds
        if not stable or seconds == self.confirmed:
            return None
        self.confirmed = seconds
        return {"type": "round_clock", "time": timestamp, "seconds": seconds}


class PurdueBoardDetector:
    def __init__(self):
        path = Path(__file__).with_name("templates") / "purdue-board-header.png"
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise ValueError(f"Missing scoreboard header template: {path}")
        self.template = cv2.Laplacian(image, cv2.CV_32F)

    def locate(self, frame):
        height, width = frame.shape[:2]
        region = frame[round(280 * height / 1080):round(360 * height / 1080),
                       round(610 * width / 1920):round(1390 * width / 1920)]
        gray = cv2.cvtColor(cv2.resize(region, (780, 80)), cv2.COLOR_BGR2GRAY)
        search = cv2.Laplacian(gray, cv2.CV_32F)
        _, similarity, _, (x, y) = cv2.minMaxLoc(
            cv2.matchTemplate(search, self.template, cv2.TM_CCOEFF_NORMED)
        )
        # A VALORANT replay Tab board scored .33 here and its control frame .07.
        # The earlier .38 cutoff from the original recordings rejected that board.
        if similarity < .25:
            return None
        return (x - 32) * REFERENCE[0] / 1920, (y - 36) * REFERENCE[1] / 1080


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", help="Video, image, or capture-device index")
    parser.add_argument("--desktop", type=int, metavar="DISPLAY", help="Capture a Windows display by DXcam output index")
    parser.add_argument("--adapter", type=int, default=0, help="DXcam graphics adapter index")
    parser.add_argument("--capture-fps", type=int, default=60, help="Windows desktop capture polling rate")
    parser.add_argument("--list-displays", action="store_true", help="List Windows DXcam adapters and displays")
    parser.add_argument("--check-capture", action="store_true", help="Report the selected Windows display's frame dimensions")
    parser.add_argument("--assets", type=Path, default=project.ASSETS,
                        help="VAL26 public/assets directory (default: the checkout from spectra.py setup)")
    parser.add_argument("--spike-template", type=Path, default=project.SPIKE_TEMPLATE,
                        help="Planted-spike icon (default: the bundled template)")
    parser.add_argument("--layout", choices=("broadcast", "purdue"), default="purdue")
    parser.add_argument("--events-only", action="store_true", help="Skip scoreboard OCR")
    parser.add_argument("--scoreboard-hz", type=float, default=4)
    parser.add_argument("--tesseract-library", help="Path to the Tesseract shared library or DLL")
    parser.add_argument("--tessdata", type=Path)
    parser.add_argument("--language", default="eng")
    parser.add_argument("--health-bars", action="store_true", help="Read approximate fill from the top-HUD bars")
    parser.add_argument("--kill-names", action="store_true", help="Read victim names from confirmed supported kill-feed rows")
    parser.add_argument("--round-wins", action="store_true", help="Read score increments from the standard 1080p observer HUD")
    parser.add_argument("--time-origin", type=float, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.list_displays:
        try:
            dxcam = dxcam_module()
            print(dxcam.device_info(), file=sys.stderr)
            print(dxcam.output_info(), file=sys.stderr)
        except (RuntimeError, OSError) as error:
            parser.error(str(error))
        return
    if (args.source is None) == (args.desktop is None):
        parser.error("Choose one input: a video/device source or --desktop DISPLAY")
    if args.desktop is not None and (args.desktop < 0 or args.adapter < 0 or args.capture_fps < 1):
        parser.error("Desktop capture requires nonnegative adapter and display indexes and a positive FPS")
    if args.check_capture and args.desktop is None:
        parser.error("--check-capture requires --desktop")
    if not args.check_capture and not args.assets.is_dir():
        parser.error(f"Cannot find the VAL26 assets at {args.assets}. Run `python spectra.py setup` or pass --assets")
    if not args.check_capture and not args.spike_template.is_file():
        parser.error(f"Cannot find the spike template at {args.spike_template}")
    if args.scoreboard_hz <= 0:
        parser.error("--scoreboard-hz must be positive")

    # The panel stops the reader with CTRL_BREAK on Windows and SIGTERM
    # elsewhere. Treat either like Ctrl+C so the capture and OCR are released.
    stop_signal = getattr(signal, "SIGBREAK", None) if os.name == "nt" else signal.SIGTERM
    if stop_signal is not None:
        signal.signal(stop_signal, signal.default_int_handler)
    reader = event_ocr = capture = None
    try:
        if args.desktop is not None:
            capture = DesktopCapture(args.adapter, args.desktop, args.capture_fps)
            _, initial_frame = capture.read()
            height, width = initial_frame.shape[:2]
            if not 1.74 <= width / height <= 1.81:
                parser.error(f"Desktop capture is {width}x{height}; select a 16:9 display for the calibrated HUD")
            if initial_frame.max() == 0:
                parser.error("Desktop capture returned an all-black frame. Check the display and window mode")
            print(f"Capturing desktop {args.adapter}:{args.desktop} at {width}x{height} "
                  f"(up to {args.capture_fps} FPS)", file=sys.stderr)
            if args.check_capture:
                return
            is_live, fps = True, args.capture_fps
        else:
            is_live = args.source.isdecimal()
            capture = cv2.VideoCapture(int(args.source) if is_live else args.source)
            if not capture.isOpened():
                parser.error(f"Cannot open source: {args.source}")
            fps = capture.get(cv2.CAP_PROP_FPS) or 30

        templates = (
            template_masks(args.assets / "weapons", "Killfeed"),
            template_masks(args.assets / "shields", ""),
            template_masks(args.assets / "roundWinReason", ""),
        )
        if not templates[0]:
            parser.error(f"No weapon templates found under {args.assets / 'weapons'}")
        fast = FastEvents(args.spike_template, templates[0], args.layout)
        detector = PurdueBoardDetector() if args.layout == "purdue" and not args.events_only else None
        portraits = PortraitCache(PortraitMatcher(args.assets)) if detector else None
        if not args.events_only:
            reader = PersistentOCR(args.tesseract_library, args.tessdata, args.language)
        read_hud_clock = args.layout == "purdue" and (not args.events_only or args.round_wins)
        if args.round_wins or args.kill_names or read_hud_clock:
            event_ocr = PersistentOCR(args.tesseract_library, args.tessdata, args.language)
        rounds = RoundWinDetector(event_ocr) if args.round_wins else None
        clock = HudClockDetector(event_ocr) if read_hud_clock else None
        health = HudHealthBars() if args.health_bars else None
        carrier = SpikeCarrierDetector(fast.spike) if args.layout == "purdue" else None
        deaths = HudDeathDetector() if args.layout == "purdue" else None
        read_frames(args, capture, is_live, fps, reader, event_ocr, rounds, clock, health, fast, detector, templates,
                    time_origin=args.time_origin, portraits=portraits, carrier=carrier, deaths=deaths)
    except (RuntimeError, OSError, IndexError, ValueError) as error:
        parser.error(str(error))
    except KeyboardInterrupt:
        print("Reader stopped.", file=sys.stderr)
    finally:
        if capture is not None:
            capture.release()
        if event_ocr is not None:
            event_ocr.close()
        if reader is not None:
            reader.close()


def read_frames(args, capture, is_live, fps, reader, event_ocr, rounds, clock, health, fast, detector, templates,
                time_origin=None, portraits=None, carrier=None, deaths=None):
    started = time.monotonic() if time_origin is None else time_origin
    next_board = 0.0
    frame_number = 0
    def run_scoreboard(frame, timestamp, offset):
        before = reader.calls, reader.cache_hits, portraits.matches if portraits else 0
        state = extract(frame, args.assets, args.layout, reader, templates, offset, portraits)
        result = {"type": "scoreboard", "time": timestamp, "data": state,
                  "ocr_calls": reader.calls - before[0],
                  "ocr_cache_hits": reader.cache_hits - before[1]}
        if portraits:
            result["portrait_matches"] = portraits.matches - before[2]
        return result

    pending = None
    board_visible = None
    with ThreadPoolExecutor(max_workers=1) as pool:
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            timestamp = time.monotonic() - started if is_live else frame_number / fps
            frame_number += 1
            for event in fast.scan(frame, timestamp):
                if args.kill_names and event_ocr is not None:
                    height, width = frame.shape[:2]
                    for box_key, cache_key, value_key, review_key in (
                        ("attacker_crop_1080p", "kill_attacker", "attacker", "attacker_review"),
                        ("victim_crop_1080p", "kill_victim", "victim", "victim_review"),
                    ):
                        box = event.get(box_key)
                        if not box:
                            continue
                        left, top, right, bottom = (
                            round(value * (width / 1920 if i % 2 == 0 else height / 1080))
                            for i, value in enumerate(box)
                        )
                        crop = frame[max(0, top):min(height, bottom), max(0, left):min(width, right)]
                        if crop.shape[0] < 8 or crop.shape[1] < 12:
                            continue
                        result = event_ocr.read(cache_key, crop, "name")
                        if result["value"] is not None:
                            event[value_key] = result["value"]
                            event[review_key] = result["review"]
                print(json.dumps({"time": timestamp, **event}), flush=True)
            if rounds is not None:
                result = rounds.scan(frame, timestamp)
                if result is not None:
                    if result["type"] == "hud_score":
                        result["spike_planted"] = fast.planted
                    print(json.dumps({"time": timestamp, **result}), flush=True)
                    if result["type"] == "round_won" and fast.planted:
                        fast.planted = False
                        fast.spike_seen = 0
                        print(json.dumps({"time": timestamp, "type": "planted_indicator_cleared",
                                          "source": "round_won"}), flush=True)
            if clock is not None:
                result = clock.scan(frame, timestamp)
                if result is not None:
                    print(json.dumps(result), flush=True)
            if health is not None:
                result = health.scan(frame, timestamp)
                if result is not None:
                    print(json.dumps({"time": timestamp, **result}), flush=True)
            if carrier is not None:
                result = carrier.scan(frame, timestamp)
                if result is not None:
                    print(json.dumps({"time": timestamp, **result}), flush=True)
            if deaths is not None:
                result = deaths.scan(frame, timestamp)
                if result is not None:
                    print(json.dumps({"time": timestamp, **result}), flush=True)
            if args.events_only:
                continue
            offset = detector.locate(frame) if detector else (0, 0)
            visible = offset is not None
            if detector and visible != board_visible:
                board_visible = visible
                print(json.dumps({"time": timestamp, "type": "scoreboard_visibility",
                                  "visible": visible}), flush=True)
            if pending is not None and pending.done():
                result = pending.result()
                if visible:
                    print(json.dumps(result), flush=True)
                pending = None
            if visible and pending is None and timestamp >= next_board:
                next_board = timestamp + 1 / args.scoreboard_hz
                pending = pool.submit(run_scoreboard, frame, timestamp, offset)
        if pending is not None:
            result = pending.result()
            if board_visible is not False:
                print(json.dumps(result), flush=True)

if __name__ == "__main__":
    main()

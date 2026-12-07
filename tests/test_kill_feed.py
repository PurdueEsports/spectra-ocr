import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reader"))

import project  # noqa: E402
from extract_broadcast_frame import match_icon, spike_mask, template_masks  # noqa: E402
from live_broadcast_reader import FastEvents, PersistentOCR  # noqa: E402


def sample_weapons():
    weapons_dir = project.ASSETS / "weapons"
    if weapons_dir.is_dir():
        loaded = template_masks(weapons_dir, "Killfeed")
        if loaded:
            return loaded
    mask = np.zeros((24, 70), np.float32)
    mask[8:15, 4:66] = 1.0
    mask[14:21, 18:28] = 1.0
    mask[4:9, 34:44] = 1.0
    return {"Vandal": mask}


def draw_kill_banner(
    frame,
    slot,
    split_in_area,
    direction,
    weapon_mask,
    attacker_text=None,
    victim_text=None,
    attacker_span=150,
    guild_tag=None,
):
    """Draw a synthetic 1080p Purdue kill-feed row onto `frame`."""
    center = 25 + 39 * slot
    y0, y1 = 90 + center - 14, 90 + center + 15
    split_x = 1400 + split_in_area
    teal = (175, 185, 100)
    red = (75, 70, 165)
    left_color = teal if direction == 0 else red
    right_color = red if direction == 0 else teal

    # Weapon icon sits left of split_x, resized to ~64x22 (mirrored relative to scoreboard).
    w_w = 64
    w_h = max(6, min(22, round(w_w * weapon_mask.shape[0] / weapon_mask.shape[1])))
    sprite = cv2.resize(cv2.flip(weapon_mask, 1), (w_w, w_h)) > 0.5
    weapon_left = split_x - 12 - w_w
    banner_left = max(1080, weapon_left - attacker_span)
    banner_right = 1858

    frame[y0:y1, banner_left:split_x] = left_color
    frame[y0:y1, split_x:banner_right] = right_color

    # Simulated killer portrait to the left of banner_left.
    frame[y0:y1, max(1020, banner_left - 34):banner_left] = (120, 130, 140)

    wy = y0 + (29 - w_h) // 2
    frame[wy:wy + w_h, weapon_left:weapon_left + w_w][sprite] = (245, 245, 245)

    text_y = y0 + 20
    if attacker_text:
        full_attacker = f"{guild_tag} {attacker_text}" if guild_tag else attacker_text
        size, _ = cv2.getTextSize(full_attacker, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
        ax = max(banner_left + 6, weapon_left - 14 - size[0])
        cv2.putText(frame, full_attacker, (ax, text_y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (248, 248, 248), 2)
    if victim_text:
        vsize, _ = cv2.getTextSize(victim_text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
        vx = max(split_x + 12, banner_right - 14 - vsize[0])
        cv2.putText(frame, victim_text, (vx, text_y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (248, 248, 248), 2)


class KillFeedTests(unittest.TestCase):
    def test_match_icon_locate_option_preserves_default_shape(self):
        weapons = sample_weapons()
        template = next(iter(weapons.values()))
        sprite = cv2.resize(template, (60, max(6, round(60 * template.shape[0] / template.shape[1])))) > 0.5
        mask = np.zeros((32, 140), bool)
        mask[4:4 + sprite.shape[0], 35:35 + sprite.shape[1]] = sprite

        plain = match_icon(mask, weapons, range(56, 66, 2), minimum=0.60, margin=0.02)
        self.assertNotIn("box", plain)
        self.assertIsNotNone(plain["value"])

        located = match_icon(mask, weapons, range(56, 66, 2), minimum=0.60, margin=0.02, locate=True)
        self.assertIn("box", located)
        self.assertEqual(located["box"][0], 35)
        self.assertEqual(located["value"], plain["value"])

    def test_purdue_feed_emits_attacker_and_victim_crops_once(self):
        weapons = sample_weapons()
        weapon_name, weapon_mask = next(iter(weapons.items()))
        fast = FastEvents(project.SPIKE_TEMPLATE, weapons, layout="purdue")

        frame = np.full((1080, 1920, 3), 50, np.uint8)
        draw_kill_banner(
            frame, slot=0, split_in_area=260, direction=0, weapon_mask=weapon_mask,
            attacker_text="Flint", guild_tag="TAG", victim_text="Keel",
        )
        # Wide row where killer name extends left of x = 1400.
        draw_kill_banner(
            frame, slot=1, split_in_area=155, direction=1, weapon_mask=weapon_mask,
            attacker_text="LongPlayerName", attacker_span=190, victim_text="Otter",
        )
        scaled_1440p = cv2.resize(frame, (2560, 1440), interpolation=cv2.INTER_AREA)

        for i in range(3):
            self.assertEqual(fast.scan_purdue_feed(scaled_1440p), [], f"frame {i + 1}")
        events = fast.scan_purdue_feed(scaled_1440p)
        self.assertEqual(len(events), 2)
        self.assertEqual(fast.scan_purdue_feed(scaled_1440p), [])

        first, second = events
        self.assertEqual(first["killer_color"], "teal")
        self.assertEqual(first["weapon"]["value"], weapon_name)
        self.assertNotIn("box", first["weapon"])
        self.assertIn("attacker_crop_1080p", first)
        self.assertIn("victim_crop_1080p", first)
        ax0, ay0, ax1, ay1 = first["attacker_crop_1080p"]
        self.assertLess(ax0, ax1)
        self.assertLess(ay0, ay1)
        self.assertLessEqual(ax1, first["victim_crop_1080p"][0])

        self.assertEqual(second["killer_color"], "red")
        self.assertIn("attacker_crop_1080p", second)
        self.assertLess(second["attacker_crop_1080p"][0], 1400)

    def test_control_frames_emit_no_kill_events(self):
        weapons = sample_weapons()
        fast = FastEvents(project.SPIKE_TEMPLATE, weapons, layout="purdue")
        # Warm tan scenery and single-color bars should never trigger kill events.
        tan_frame = np.full((1080, 1920, 3), (110, 145, 180), np.uint8)
        tan_frame[90:200, 1400:1900] = (75, 70, 165)
        for _ in range(6):
            self.assertEqual(fast.scan_purdue_feed(tan_frame), [])

    def test_attacker_and_victim_ocr_use_darkest_channel_on_teal_and_red(self):
        try:
            ocr = PersistentOCR(None, None, "eng")
        except (OSError, RuntimeError) as error:
            self.skipTest(f"Tesseract unavailable: {error}")
        self.addCleanup(ocr.close)

        weapons = sample_weapons()
        _, weapon_mask = next(iter(weapons.items()))
        frame = np.full((1080, 1920, 3), 40, np.uint8)
        draw_kill_banner(
            frame, slot=0, split_in_area=250, direction=0, weapon_mask=weapon_mask,
            attacker_text="ALPHA", victim_text="BRAVO",
        )
        draw_kill_banner(
            frame, slot=1, split_in_area=240, direction=1, weapon_mask=weapon_mask,
            attacker_text="CHARLIE", victim_text="DELTA",
        )
        fast = FastEvents(project.SPIKE_TEMPLATE, weapons, layout="purdue")
        events = []
        for _ in range(4):
            events.extend(fast.scan_purdue_feed(frame))
        self.assertEqual(len(events), 2)
        for event, expected_a, expected_v in zip(events, ("ALPHA", "CHARLIE"), ("BRAVO", "DELTA")):
            ax0, ay0, ax1, ay1 = event["attacker_crop_1080p"]
            vx0, vy0, vx1, vy1 = event["victim_crop_1080p"]
            attacker_read = ocr.read("kill_attacker", frame[ay0:ay1, ax0:ax1], "name")
            victim_read = ocr.read("kill_victim", frame[vy0:vy1, vx0:vx1], "name")
            self.assertIn(expected_a, (attacker_read["value"] or "").upper())
            self.assertIn(expected_v, (victim_read["value"] or "").upper())


if __name__ == "__main__":
    unittest.main()

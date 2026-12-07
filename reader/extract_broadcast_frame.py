"""Extract a single observer frame using the supplied broadcast layout.

Requires Python, opencv-python-headless, numpy, and Tesseract with English data.
Coordinates are calibrated to the sample and scaled to frames with the same framing.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import functools
import json
from pathlib import Path
import re
import subprocess

import cv2
import numpy as np

import project

REFERENCE = (1432, 807)
PURDUE_CLOCK_1440P = (1231, 39, 1326, 87)
ROW_Y = [264, 290, 315, 341, 366, 437, 462, 488, 514, 539]
# Spike-carrier icon similarity. On two 1024x575 screenshots the icon scored
# .62-.69 and every other top-bar slot and Tab margin under .07. Between the
# two cutoffs the reading is unknown.
CARRIER_SIMILARITY = .55
CARRIER_CLEAR = .40
CELLS = {
    "name": (478, 570), "ultimate": (628, 675), "kills": (701, 724),
    "deaths": (731, 753), "assists": (761, 784), "credits": (925, 959),
    "ping": (980, 1003),
}
FORMATS = {
    "ultimate": r"READY|[0-9]{1,2}/[0-9]{1,2}",
    "kills": r"[0-9]{1,2}", "deaths": r"[0-9]{1,2}", "assists": r"[0-9]{1,2}",
    "credits": r"[0-9]{1,4}", "ping": r"[0-9]{1,3}", "number": r"[0-9]{1,3}",
    "clock": r"[0-9]{1,2}:[0-5][0-9]", "hud_score": r"[0-9]{1,2}",
}


def read_text(crop, field, tesseract="tesseract"):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, None, fx=6, fy=6, interpolation=cv2.INTER_CUBIC)
    variants = ((145, 7), (165, 7), (130, 7), (155, 8))
    readings = []
    for threshold, page_mode in variants:
        prepared = np.where(gray >= threshold, 0, 255).astype(np.uint8)
        prepared = cv2.copyMakeBorder(prepared, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
        command = [tesseract, "stdin", "stdout", "--psm", str(page_mode)]
        if field in FORMATS:
            command += ["-c", "tessedit_char_whitelist=0123456789,/:READY"]
        result = subprocess.run(
            command, input=cv2.imencode(".png", prepared)[1].tobytes(),
            capture_output=True, check=True,
        )
        value = result.stdout.decode().strip()
        if field in FORMATS:
            value = re.sub(r"[\s,]", "", value).upper()
            if not re.fullmatch(FORMATS[field], value):
                continue
        if value:
            readings.append(value)
    votes = Counter(readings)
    if not votes:
        return {"value": None, "votes": {}, "review": True}
    value, count = votes.most_common(1)[0]
    return {
        "value": int(value) if value.isdecimal() and field in FORMATS else value,
        "votes": dict(votes),
        "review": count < 3 or len(votes) > 1,
    }


def mask_credit_symbol(crop, threshold=130):
    """Blank the leading credit symbol so OCR can't read it as an extra digit.

    The Purdue board centers "¤ 100" in the credits cell. The symbol is the
    first glyph group, separated from the digits by a wider gap than the
    spacing within the symbol or between digits. Leave the crop unchanged
    unless that group is present, glyph-sized, and followed by digits.
    """
    ink = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) >= threshold
    rows = np.flatnonzero(ink.any(axis=1))
    columns = ink.sum(axis=0) >= 2
    edges = np.flatnonzero(np.diff(np.r_[False, columns, False]))
    runs = list(zip(edges[::2], edges[1::2]))
    if not rows.size or len(runs) < 2:
        return crop
    gap = max(1, round(crop.shape[0] * .1))
    groups = [list(runs[0])]
    for left, right in runs[1:]:
        if left - groups[-1][1] <= gap:
            groups[-1][1] = right
        else:
            groups.append([left, right])
    first_left, first_right = groups[0]
    if len(groups) < 2 or first_right - first_left > 1.2 * (rows[-1] - rows[0] + 1):
        return crop
    cleaned = crop.copy()
    cleaned[:, :first_right] = 0
    return cleaned


def red_icon(image):
    b, g, r = cv2.split(image.astype(np.int16))
    # The planted icon is saturated red (r - g above 130). Warm walls such
    # as Summit's tan plaster reach r - g 44 and r - b 72, and the earlier
    # 30/25 cutoffs flooded the timer crop on those backgrounds.
    return (r - g > 70) & (r - b > 60) & (r > 105)


@functools.lru_cache(maxsize=4)
def spike_mask(path=project.SPIKE_TEMPLATE):
    """The spike icon's shape from the red planted-spike template.

    The white carrier icon below a top-bar portrait and beside a Tab row has
    the same triangle and holes, so its white mask matches this one.
    """
    source = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if source is None:
        raise ValueError(f"Cannot read planted-spike template: {path}")
    mask = red_icon(source).astype(np.uint8)
    x, y, width, height = cv2.boundingRect(mask)
    if not width or not height:
        raise ValueError("Planted-spike template must contain the red icon")
    return mask[y:y + height, x:x + width].astype(np.float32)


def carrier_icon(mask, widths, template=None):
    """Whether a white mask shows the spike-carrier icon: True, False, or None when unclear."""
    if mask.mean() > .5:
        # Bright scenery floods the mask and can't confirm either way.
        return {"value": None, "similarity": None, "review": True}
    result = match_icon(mask, {"spike": spike_mask() if template is None else template}, widths)
    similarity = result["candidates"][0]["similarity"] if result["candidates"] else 0.0
    value = True if similarity >= CARRIER_SIMILARITY else False if similarity < CARRIER_CLEAR else None
    return {"value": value, "similarity": similarity, "review": value is None}


def template_masks(directory, suffix):
    masks = {}
    for path in sorted(directory.glob(f"*{suffix}.webp")):
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
        name = path.stem.removesuffix(suffix) if suffix else path.stem
        if image is None or image.ndim != 3 or image.shape[2] != 4 or name in ("", "Unknown", "None"):
            continue
        mask = (image[:, :, 3] > 100).astype(np.uint8)
        x, y, width, height = cv2.boundingRect(mask)
        if width and height:
            masks[name] = mask[y:y + height, x:x + width].astype(np.float32)
    return masks


def match_icon(mask, templates, widths, minimum=0.70, margin=0.05, locate=False):
    candidates = []
    mask = mask.astype(np.float32)
    for name, template in templates.items():
        best = 0.0
        best_box = None
        for width in widths:
            height = round(width * template.shape[0] / template.shape[1])
            if not 2 <= height <= mask.shape[0] or width > mask.shape[1]:
                continue
            sprite = cv2.resize(template, (width, height))
            _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(mask, sprite, cv2.TM_CCOEFF_NORMED))
            if float(score) > best:
                best = float(score)
                best_box = (int(x), int(y), int(width), int(height))
        candidates.append((best, name, best_box))
    top = sorted(candidates, key=lambda item: (item[0], item[1]), reverse=True)[:3]
    accept = bool(top and top[0][0] >= minimum and (len(top) == 1 or top[0][0] - top[1][0] >= margin))
    result = {
        "value": top[0][1] if accept else None,
        "candidates": [{"value": name, "similarity": round(score, 3)} for score, name, _ in top],
        "review": not accept,
    }
    if locate and top:
        result["box"] = list(top[0][2]) if top[0][2] is not None else None
    return result


def extract(frame, assets, layout="broadcast", live_reader=None, loaded_templates=None, board_offset=(0, 0),
            portraits=None):
    height, width = frame.shape[:2]
    sx, sy = width / REFERENCE[0], height / REFERENCE[1]

    def crop(box):
        l, t, r, b = box
        return frame[round(t * sy):round(b * sy), round(l * sx):round(r * sx)]

    def board_crop(box):
        dx, dy = board_offset
        l, t, r, b = box
        return crop((l + dx, t + dy, r + dx, b + dy))

    def icon(box, templates, widths, empty=None, **confidence):
        mask = board_crop(box).min(axis=2) > 175
        if empty is not None and mask.mean() < .01:
            # A blank cell is a known value (no shield), not an unreadable one.
            return {"value": empty, "candidates": [], "review": False}
        return match_icon(mask, templates, sorted({max(1, round(w * sx)) for w in widths}), **confidence)

    rows = ROW_Y
    columns = CELLS
    window = 8
    top_side = "attack"
    jobs = {}
    hud = {
        "attacker_score": ("number", (600, 19, 631, 47)),
        "defender_score": ("number", (804, 19, 840, 47)),
        "clock": ("clock", (691, 19, 745, 45)),
        "observed_player": ("name", (84, 612, 154, 638)),
        "observed_health": ("number", (430, 749, 487, 781)),
        "observed_armor": ("number", (402, 757, 428, 774)),
        "observed_weapon_text": ("name", (1315, 651, 1411, 665)),
        "scoreboard_header": ("name", (425, 229, 1009, 250)),
    }
    if layout == "purdue":
        # Project native calibration onto the extractor's shared coordinate space.
        def normalized(box):
            return tuple(v * (REFERENCE[0] / 2560 if i % 2 == 0 else REFERENCE[1] / 1440)
                         for i, v in enumerate(box))

        rows = [y * REFERENCE[1] / 1440 for y in (475, 521, 567, 612, 657, 780, 826, 871, 916, 961)]
        columns = {key: (left * REFERENCE[0] / 2560, right * REFERENCE[0] / 2560)
                   for key, (left, right) in {
            "name": (852, 1050), "ultimate": (1122, 1208), "kills": (1253, 1289),
            # Credits start left of the digits so the centered ¤ symbol stays whole.
            "deaths": (1310, 1342), "assists": (1364, 1392), "credits": (1616, 1713),
            "ping": (1750, 1784),
        }.items()}
        hud = {key: (kind, normalized(box)) for key, (kind, box) in {
            "attacker_score": ("number", (828, 723, 854, 754)),
            "defender_score": ("number", (828, 686, 854, 716)),
            "observed_player": ("name", (154, 1094, 389, 1135)),
            "observed_health": ("number", (770, 1340, 869, 1390)),
            "observed_armor": ("number", (725, 1353, 757, 1385)),
            "scoreboard_header": ("name", (824, 417, 1790, 449)),
            "spike_hud_label": ("name", (2300, 811, 2399, 849)),
            "clock": ("clock", PURDUE_CLOCK_1440P),
            "hud_left_score": ("hud_score", (1082, 42, 1115, 83)),
            "hud_right_score": ("hud_score", (1449, 42, 1482, 83)),
        }.items()}
    for row, y in enumerate(rows):
        for field, (left, right) in columns.items():
            jobs[row, field] = (field, (left, y - window, right, y + window))
    if live_reader is not None:
        hud.pop("observed_health", None)
    jobs.update(hud)

    def prepared(image, field):
        return mask_credit_symbol(image) if layout == "purdue" and field == "credits" else image

    if live_reader is None:
        tesseract = project.tesseract_executable()

        def run(job):
            field, box = job
            return read_text(prepared(crop(box), field), field, tesseract)

        with ThreadPoolExecutor(max_workers=6) as pool:
            text = dict(zip(jobs, pool.map(run, jobs.values())))
    else:
        board_fields = {"scoreboard_header"}
        if layout == "purdue":
            board_fields.update(("attacker_score", "defender_score"))
        text = {}
        for key, (field, box) in jobs.items():
            select_crop = board_crop if isinstance(key, tuple) or key in board_fields else crop
            text[key] = live_reader.read(key, prepared(select_crop(box), field), field)

    if layout == "purdue":
        # The top board row keeps one team all map, but its tint follows the
        # current side: teal while defending, red after the halftime swap.
        def redness(y):
            b, g, r = board_crop((820 * REFERENCE[0] / 1920, y - 6,
                                  930 * REFERENCE[0] / 1920, y + 6)).reshape(-1, 3).mean(axis=0)
            return r - g
        top_side = "attack" if redness(rows[0]) > redness(rows[5]) else "defense"
    weapons, shields, outcomes = loaded_templates or (
        template_masks(assets / "weapons", "Killfeed"),
        template_masks(assets / "shields", ""),
        template_masks(assets / "roundWinReason", ""),
    )
    players = []
    for row, y in enumerate(rows):
        player = {field: text[row, field] for field in CELLS}
        player["side"] = top_side if row < 5 else ("defense" if top_side == "attack" else "attack")
        player["row"] = row + 1
        player["weapon"] = icon((790, y - 12, 875, y + 11), weapons, range(15, 75))
        player["armor_icon"] = icon(
            (878, y - 9, 900, y + 9), shields, range(8, 18), empty="None", minimum=0.67, margin=0.025,
        )
        players.append(player)
    if layout == "purdue" and portraits is not None:
        # The row portrait identifies a player whose name OCR can't read.
        left, right = (x * REFERENCE[0] / 2560 for x in (760, 816))
        half = 26 * REFERENCE[1] / 1440
        agents = portraits.identify([board_crop((left, y - half, right, y + half)) for y in rows])
        for player, agent in zip(players, agents):
            player["agent"] = agent
    if layout == "purdue":
        # The carrier's row has the white spike icon on a tan square left of
        # the portrait.
        left, right = (x * REFERENCE[0] / 2560 for x in (704, 762))
        half = 26 * REFERENCE[1] / 1440
        widths = sorted({max(1, round(w * sx)) for w in range(22, 33)})
        for player, y in zip(players, rows):
            mask = board_crop((left, y - half, right, y + half)).min(axis=2) > 175
            player["spike"] = carrier_icon(mask, widths)

    if layout == "purdue":
        for field, fallback in (("attacker_score", "hud_right_score"),
                                ("defender_score", "hud_left_score")):
            if live_reader is not None:
                text[field] = live_reader.resolve_score(field, text[fallback], text[field])
            elif text[field]["value"] is None and text[fallback]["value"] is not None:
                text[field] = dict(text[fallback], source=fallback)
        # The score boxes are named for the first half: bottom row attacking,
        # top row defending. Persistent scores stay keyed by row position, then
        # the labels follow the sides after halftime.
        if top_side == "attack":
            text["attacker_score"], text["defender_score"] = (
                text["defender_score"], text["attacker_score"])
    round_history = []
    attacker_score = text["attacker_score"]["value"]
    defender_score = text["defender_score"]["value"]
    # The sample uses standard 12-round halves. Calibrated centers exclude the halftime divider.
    centers = [499, 515, 532, 548, 564, 580, 596, 613, 629, 645, 661, 677,
               710, 726, 742, 758, 775, 791, 808, 824, 840, 856, 872, 888]
    history_y = (("attack_row", 391), ("defense_row", 411))
    if layout == "purdue":
        # Fitted to icon centres on first- and second-half live boards.
        # Rounds 13-24 start after the halftime divider.
        centers = [(889 + 28.8 * i) * REFERENCE[0] / 2560 for i in range(12)]
        centers += [(1265.5 + 29 * i) * REFERENCE[0] / 2560 for i in range(12)]
        top, bottom = 703 * REFERENCE[1] / 1440, 735 * REFERENCE[1] / 1440
        # Past icons take their row's current colour, so the attacking row is red.
        history_y = ((("attack_row", top), ("defense_row", bottom)) if top_side == "attack"
                     else (("attack_row", bottom), ("defense_row", top)))
    if isinstance(attacker_score, int) and isinstance(defender_score, int):
        played = attacker_score + defender_score
        for index, x in enumerate(centers[:played]):
            candidates = {}
            for side, y in history_y:
                b, g, r = cv2.split(board_crop((x - 7, y - 7, x + 8, y + 7)).astype(np.int16))
                if side == "attack_row" and layout == "purdue":
                    # The Tab board is translucent. Warm scenery such as
                    # Summit's tan walls (r - g up to 44) filled the looser
                    # mask, while red icons measure r - g 66+, r - b 77+.
                    mask = (r - g > 50) & (r - b > 40) & (r > 100)
                elif side == "attack_row":
                    mask = (r - g > 19) & (r - b > 7) & (r > 100)
                else:
                    mask = (g - r > 17) & (b - r > 10) & (g > 90)
                templates, confidence = outcomes, {"minimum": 0.52, "margin": 0.07}
                if layout == "purdue":
                    # Small compressed icons blur kills into detonated. A row
                    # that attacked in this round can't win by defuse or
                    # timeout, and a defending row can't win by detonation,
                    # so only kills vs. one other reason is left to separate.
                    mask = cv2.GaussianBlur(mask.astype(np.float32), (3, 3), 0)
                    attacked = (side == "attack_row") == ((index < 12) == (played < 12))
                    legal = {"kills", "detonated"} if attacked else {"kills", "defused", "timeout"}
                    templates = {k: v for k, v in outcomes.items() if k in legal}
                    confidence = {"minimum": 0.52, "margin": 0.02}
                candidates[side] = match_icon(
                    mask, templates, sorted({max(1, round(w * sx)) for w in range(6, 14)}),
                    **confidence,
                )
            accepted = [side for side, result in candidates.items() if result["value"]]
            winner = accepted[0] if len(accepted) == 1 else None
            round_history.append({
                "round": index + 1,
                "winner_display_row": winner,
                "reason": candidates[winner]["value"] if winner else None,
                "review": True,
                "candidates": candidates,
            })

    return {
        "frame": {"width": width, "height": height, "layout": layout},
        "hud": {key: text[key] for key in hud},
        "players": players,
        "round_history_candidates": round_history,
        "limitations": [
            "Single frame, calibrated regions. OCR votes and icon similarities are not probabilities.",
            "Round history matches are provisional and use display rows, not tournament team IDs.",
            "Alive state, spike possession, and round phase are not inferred.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--assets", type=Path, default=project.ASSETS, help="VAL26 public/assets directory")
    parser.add_argument("--layout", choices=("broadcast", "purdue"), default="broadcast")
    args = parser.parse_args()
    frame = cv2.imread(str(args.image))
    if frame is None:
        parser.error(f"Cannot read image: {args.image}")
    if not (args.assets / "weapons").is_dir():
        parser.error("The assets directory must contain Spectra's weapons subdirectory")
    # ASCII escapes keep the JSON intact when Windows redirects stdout in a legacy code page.
    portraits = None
    if args.layout == "purdue":
        from agent_select import PortraitCache, PortraitMatcher
        portraits = PortraitCache(PortraitMatcher(args.assets))
    print(json.dumps(extract(frame, args.assets, args.layout, portraits=portraits), indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()

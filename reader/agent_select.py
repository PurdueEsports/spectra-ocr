"""Match spectator agent-select side cards to a known manual roster."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
import json
from pathlib import Path
import subprocess
import unicodedata

import cv2
import numpy as np

from reader_relay import load_roster
import project

DEFAULT_LAYOUT = Path(__file__).with_name("templates") / "agent-select-side-columns.json"
ICON_VARIANTS = {"GumshoeCam", "PineEvolution", "RiftTargeting", "SmonkNotDeadYet"}


def load_layout(path):
    layout = json.loads(path.read_text(encoding="utf-8"))
    width, height = layout["reference_size"]
    if width <= 0 or height <= 0:
        raise ValueError("Reference image dimensions must be positive")
    columns = layout["columns"]
    if [column["side"] for column in columns] != ["left", "right"]:
        raise ValueError("Layout must define left and right columns in that order")
    for column in columns:
        if column.get("label_color") not in (None, "teal", "red") or len(column["slots"]) != 5:
            raise ValueError("Each column needs five slots and a valid label color")
        for slot in column["slots"]:
            for field in ("portrait", "name"):
                x1, y1, x2, y2 = slot[field]
                if not (0 <= x1 < x2 <= width and 0 <= y1 < y2 <= height):
                    raise ValueError(f"{field} box is outside the layout reference image")
    return layout


class PortraitMatcher:
    def __init__(self, assets):
        self.templates = {}
        for path in sorted((assets / "agents").glob("*Icon.webp")):
            agent = path.stem.removesuffix("Icon")
            if not agent or agent in ICON_VARIANTS:
                continue
            image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
            if image is None or image.ndim != 3 or image.shape[2] != 4:
                continue
            variants = []
            for size in (65, 74, 83, 91, 100, 110, 120, 131, 143):
                square = cv2.resize(image, (size, size), interpolation=cv2.INTER_AREA)
                center = square[round(size * .20):round(size * .73),
                                round(size * .20):round(size * .82)]
                rgb = center[:, :, :3].astype(np.float32)
                mask = (center[:, :, 3] > 220).astype(np.uint8)
                if mask.any():
                    variants.extend(((rgb, mask), (cv2.flip(rgb, 1), cv2.flip(mask, 1))))
            if variants:
                self.templates[agent] = variants
        if not self.templates:
            raise ValueError(f"No agent icon templates found under {assets / 'agents'}")

    def match(self, crop):
        scene = crop.astype(np.float32)
        ranks = []
        height, width = scene.shape[:2]
        for agent, templates in self.templates.items():
            best = 0.0
            for icon, mask in templates:
                if icon.shape[0] > height or icon.shape[1] > width:
                    continue
                # The mask removes transparent pixels. Mirrored templates cover
                # the portrait orientation used on the opposing side.
                result = cv2.matchTemplate(scene, icon, cv2.TM_CCOEFF_NORMED, mask=mask)
                finite = result[np.isfinite(result)]
                if finite.size:
                    best = max(best, min(1.0, float(finite.max())))
            ranks.append((best, agent))
        ranks.sort(reverse=True)
        best, agent = ranks[0]
        runner_up = ranks[1][0] if len(ranks) > 1 else 0.0
        return {
            "value": agent if best >= .64 and best - runner_up >= .075 else None,
            "candidates": [{"agent": key, "similarity": round(score, 3)} for score, key in ranks[:3]],
        }


def read_labels(crop, color, executable, language):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    brightest = crop.max(axis=2)
    variants = [
        (gray, 0, 6), (gray, 85, 7), (gray, 110, 6), (gray[1:-1], 0, 7),
        (gray[1:-1], 100, 7), (gray[2:-1], 0, 7), (gray[2:-1], 100, 7),
        (brightest, 110, 6), (brightest, 135, 6), (brightest[1:-1], 0, 7),
        (brightest[1:-1], 100, 7), (brightest[2:-1], 0, 7),
    ]
    if color:
        _, green, red = cv2.split(crop.astype(np.int16))
        difference = green - red if color == "teal" else red - green
        chroma = np.clip(difference, 0, 255).astype(np.uint8)
        variants.extend(((chroma, 0, 7), (chroma[1:-1], 0, 7)))
    readings = []
    for image, cutoff, scale in variants:
        if image.size == 0:
            continue
        enlarged = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        method = cv2.THRESH_BINARY_INV | (cv2.THRESH_OTSU if cutoff == 0 else 0)
        _, mask = cv2.threshold(enlarged, cutoff, 255, method)
        mask = cv2.copyMakeBorder(mask, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
        command = [executable, "stdin", "stdout", "--psm", "7", "-l", language]
        result = subprocess.run(command, input=cv2.imencode(".png", mask)[1].tobytes(),
                                capture_output=True, timeout=10)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace").strip() or "Tesseract failed")
        label = result.stdout.decode().strip()
        if any(char.isalnum() for char in label):
            readings.append(label)
    return readings


def normalize(label):
    return "".join(char for char in unicodedata.normalize("NFKC", label).casefold()
                   if char.isalnum())


def label_forms(text):
    # The broadcast can prefix the gamertag with a team tag.
    tokens = [token for token in text.split() if normalize(token)]
    return {normalize(" ".join(tokens[index:])) for index in range(len(tokens))}


def match_player(readings, entries):
    forms = [label_forms(label) for label in readings]
    ranking = []
    for player in entries:
        aliases = {normalize(label) for label in (player["name"], *player.get("aliases", []))}
        aliases.discard("")
        scores = [max((SequenceMatcher(None, a, b).ratio() for a in aliases for b in tokens), default=0)
                  for tokens in forms]
        if scores:
            ranking.append((max(scores), sum(score >= .8 for score in scores), player))
    ranking.sort(key=lambda item: item[:2], reverse=True)
    if not ranking:
        return None, "unmatched"
    score, votes, player = ranking[0]
    other = ranking[1][0] if len(ranking) > 1 else 0
    if score == 1 and other < 1:
        return player, "exact"
    if score >= .8 and votes >= 2 and score - other >= .12:
        return player, "fuzzy"
    return None, "unmatched"


def inspect_frame(frame, layout, matcher, tesseract, language, roster):
    height, width = frame.shape[:2]
    reference_width, reference_height = layout["reference_size"]

    def crop(bounds):
        x1, y1, x2, y2 = bounds
        return frame[round(y1 * height / reference_height):round(y2 * height / reference_height),
                     round(x1 * width / reference_width):round(x2 * width / reference_width)]

    def inspect_slot(item):
        team, slot_index, column, slot = item
        portrait = crop(slot["portrait"])
        # Match all profiles at the same portrait scale range.
        x1, y1, x2, y2 = slot["portrait"]
        size = (round((x2 - x1) * 1024 / reference_width),
                round((y2 - y1) * 576 / reference_height))
        portrait = cv2.resize(portrait, size, interpolation=cv2.INTER_AREA)
        readings = read_labels(crop(slot["name"]), column.get("label_color"), tesseract, language)
        player, method = match_player(readings, roster["teams"][team]["players"] if roster else [])
        return {
            "side": column["side"],
            "select_slot": slot_index + 1,
            "name_candidates": dict(Counter(readings)),
            "player_id": player["id"] if player else None,
            "player_name": player["name"] if player else None,
            "name_match": method,
            "agent": matcher.match(portrait),
        }

    items = [(team, index, column, slot)
             for team, column in enumerate(layout["columns"])
             for index, slot in enumerate(column["slots"])]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(inspect_slot, items))



def confirm_slots(cards, roster, confirmations):
    by_slot = {(card["side"], card["select_slot"]): card for card in cards}
    seen = set()
    for confirmation in confirmations:
        try:
            side, slot, player_id = confirmation.split(":")
            key = side, int(slot)
            player_id = int(player_id)
        except ValueError as error:
            raise ValueError("Use --confirm-slot SIDE:SLOT:PLAYER_ID") from error
        if key not in by_slot or key in seen:
            raise ValueError(f"Invalid or repeated select slot {side}:{slot}")
        team = roster["teams"][0 if side == "left" else 1]
        player = next((p for p in team["players"] if p["id"] == player_id), None)
        if player is None:
            raise ValueError(f"Player ID {player_id} is outside the {side} roster")
        by_slot[key].update(player_id=player_id, player_name=player["name"], name_match="confirmed")
        seen.add(key)


def update_roster(roster, cards, allow_fuzzy):
    supported = {"exact", "confirmed"}
    if allow_fuzzy:
        supported.add("fuzzy")
    assignments = {}
    for card in cards:
        player = card["player_id"]
        agent = card["agent"]["value"]
        if player is None or agent is None or card["name_match"] not in supported:
            raise ValueError(f"Review unresolved {card['side']} select slot {card['select_slot']} before saving")
        if player in assignments:
            raise ValueError(f"Player ID {player} matched multiple cards")
        assignments[player] = agent
    expected = {player["id"] for team in roster["teams"] for player in team["players"]}
    if assignments.keys() != expected:
        raise ValueError("The cards must identify each roster player exactly once")
    for team in roster["teams"]:
        for player in team["players"]:
            player["agent"] = assignments[player["id"]]
    return roster


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--assets", type=Path, default=project.ASSETS, help="VAL26 public/assets directory")
    parser.add_argument("--layout", type=Path, default=DEFAULT_LAYOUT, help="Side-card crop layout JSON")
    parser.add_argument("--roster", type=Path, help="Manual roster for resolving the names")
    parser.add_argument("--write-roster", type=Path, help="Save an updated roster to a new file")
    parser.add_argument("--confirm-slot", action="append", default=[], metavar="SIDE:SLOT:PLAYER_ID",
                        help="Confirm a card name manually using a player ID from that side")
    parser.add_argument("--allow-fuzzy", action="store_true", help="Allow unique fuzzy name matches when saving")
    parser.add_argument("--tesseract", default="tesseract",
                        help="Tesseract executable (default: from PATH, or the Windows install folder)")
    parser.add_argument("--language", default="eng")
    args = parser.parse_args()
    if (args.write_roster or args.confirm_slot) and not args.roster:
        parser.error("--write-roster and --confirm-slot require --roster")
    try:
        frame = cv2.imread(str(args.image))
        if frame is None:
            raise ValueError(f"Cannot read image: {args.image}")
        layout = load_layout(args.layout)
        roster = load_roster(args.roster)["roster"] if args.roster else None
        results = inspect_frame(frame, layout, PortraitMatcher(args.assets),
                                project.tesseract_executable(args.tesseract), args.language, roster)
        if args.confirm_slot:
            confirm_slots(results, roster, args.confirm_slot)
        print(json.dumps({"cards": results}, indent=2, ensure_ascii=True))
        if args.write_roster:
            updated = update_roster(roster, results, args.allow_fuzzy)
            with args.write_roster.open("x", encoding="utf-8") as output:
                json.dump(updated, output, indent=2, ensure_ascii=False)
                output.write("\n")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, cv2.error, subprocess.TimeoutExpired) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

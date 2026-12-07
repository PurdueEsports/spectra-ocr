"""Fill a roster from an in-game frame when agent select was missed.

The top bar shows each team's agents in HUD slot order. The Tab board pairs
each player's name with an agent portrait, sorted by score. Agents are unique
within a team, so joining the two puts names and agents in HUD order. Either
source alone still helps: the top bar gives agents per slot, and the Tab board
gives names to match against the roster.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from itertools import permutations
import json
from pathlib import Path
import subprocess

import cv2
import numpy as np

from agent_select import PortraitMatcher, match_player, normalize, read_labels
from extract_broadcast_frame import REFERENCE
from live_broadcast_reader import HudHealthBars, PurdueBoardDetector
from reader_relay import load_roster
import project

# Top-bar portraits sit above the health bars, at the same centers (1080p).
TOP_BAR_ROWS = (24, 74)
# Tab rows, portrait and name columns of the Purdue board (1440p).
TAB_ROWS = (475, 521, 567, 612, 657, 780, 826, 871, 916, 961)
TAB_PORTRAIT = (760, 816)
TAB_NAME = (852, 1050)
# Both portraits are about 40-45 px; upscaled, they match these icon sizes.
ICON_SIZES = (74, 83, 91)
# A join needs this similarity between a Tab portrait and the slot's agent.
JOIN_SIMILARITY = .6


def tint(crop):
    """'teal' or 'red' for a HUD or Tab background, None when unclear."""
    b, g, r = crop.reshape(-1, 3).mean(axis=0)
    if r - max(b, g) > 20:
        return "red"
    if min(b, g) - r > 20:
        return "teal"
    return None


def consensus(readings):
    """The OCR reading that agrees most with the others, ignoring fragments."""
    useful = [text.strip(" |-,.;:'\"‘’") for text in readings]
    useful = [text for text in useful if len(normalize(text)) >= 3]
    if not useful:
        return None
    keys = Counter(useful)
    return max(keys, key=lambda text: (
        sum(SequenceMatcher(None, normalize(text), normalize(other)).ratio() * count
            for other, count in keys.items()), keys[text]))


def read_top_bar(frame, matcher):
    hud = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_CUBIC)
    top, bottom = TOP_BAR_ROWS

    def portrait(x):
        crop = cv2.resize(hud[top:bottom, x - 25:x + 25], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        return matcher.ranked(matcher.scores(crop, sizes=ICON_SIZES))

    centers = [x for side in HudHealthBars.CENTERS for x in side]
    with ThreadPoolExecutor(max_workers=4) as pool:
        agents = list(pool.map(portrait, centers))
    colors = [tint(hud[top + 6:bottom - 4, side[0] - 40:side[-1] + 40]) for side in HudHealthBars.CENTERS]
    return agents, colors


def read_tab(frame, matcher, tesseract, language, agents=None):
    offset = PurdueBoardDetector().locate(frame)
    if offset is None:
        return None
    dx, dy = offset[0] * 2560 / REFERENCE[0], offset[1] * 1440 / REFERENCE[1]
    board = cv2.resize(frame, (2560, 1440), interpolation=cv2.INTER_CUBIC)

    def crop(y, columns, half):
        left, right = columns
        y = round(y + dy)
        return board[y - half:y + half, round(left + dx):round(right + dx)]

    colors = [tint(crop(TAB_ROWS[index], (1250, 1600), 14)) for index in (0, 5)]

    def row(item):
        index, y = item
        portrait = cv2.resize(crop(y, TAB_PORTRAIT, 26), None, fx=1.8, fy=1.8, interpolation=cv2.INTER_CUBIC)
        readings = read_labels(crop(y, TAB_NAME, 16), colors[index // 5], tesseract, language)
        return {"row": index + 1, "readings": readings,
                "scores": matcher.scores(portrait, agents, sizes=ICON_SIZES)}

    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(row, enumerate(TAB_ROWS)))
    return {"rows": rows, "colors": colors}


def join(slots, group):
    """Best one-to-one pairing of a HUD team's slots with a Tab group's rows."""
    best, total = None, -1.0
    for order in permutations(range(5)):
        score = sum(group[row]["scores"].get(slots[slot]["agent"]["value"], 0.0)
                    for slot, row in enumerate(order))
        if score > total:
            best, total = order, score
    return best, total


def inspect_hud(frame, matcher, tesseract, language, roster):
    height, width = frame.shape[:2]
    if not 1.74 <= width / height <= 1.81:
        raise ValueError("Use a full 16:9 game frame for the top bar and Tab board")
    agents, hud_colors = read_top_bar(frame, matcher)
    slots = [{"side": "left" if index < 5 else "right", "slot": index % 5 + 1, "agent": agent,
              "name_candidates": {}, "name": None, "player_id": None, "name_match": None, "tab_row": None}
             for index, agent in enumerate(agents)]
    known = sorted({slot["agent"]["value"] for slot in slots if slot["agent"]["value"]})
    tab = read_tab(frame, matcher, tesseract, language, known if len(known) >= 8 else None)
    entries = [player for team in roster["teams"] for player in team["players"]] if roster else []
    if tab:
        groups = [tab["rows"][:5], tab["rows"][5:]]
        sides = [slots[:5], slots[5:]]
        direct = [join(sides[i], groups[i]) for i in (0, 1)]
        swapped = [join(sides[i], groups[1 - i]) for i in (0, 1)]
        swap = swapped[0][1] + swapped[1][1] > direct[0][1] + direct[1][1]
        if abs(swapped[0][1] + swapped[1][1] - direct[0][1] - direct[1][1]) < .5 and None not in hud_colors + tab["colors"]:
            # Agents barely separate the teams; the same team shares a colour.
            swap = hud_colors[0] != tab["colors"][0]
        for side in (0, 1):
            group = groups[1 - side if swap else side]
            order, _ = swapped[side] if swap else direct[side]
            for slot, row_index in zip(sides[side], order):
                row = group[row_index]
                if row["scores"].get(slot["agent"]["value"], 0.0) < JOIN_SIMILARITY:
                    continue
                player, method = match_player(row["readings"], entries)
                slot.update(tab_row=row["row"], name_candidates=dict(Counter(row["readings"])),
                            name=player["name"] if player else consensus(row["readings"]),
                            player_id=player["id"] if player else None, name_match=method)
    # Which roster team each HUD side most resembles, by matched players.
    team_of = {p["id"]: index for index, team in enumerate(roster["teams"]) for p in team["players"]} if roster else {}
    votes = [Counter(team_of[s["player_id"]] for s in side if s["player_id"] in team_of)
             for side in (slots[:5], slots[5:])]
    swapped_roster = votes[0][1] + votes[1][0] > votes[0][0] + votes[1][1]
    teams = [1, 0] if swapped_roster else [0, 1]
    if roster and tab is not None:
        # One unreadable name (Hangul, say) next to one unclaimed roster player.
        for side, source in enumerate(teams):
            side_slots = slots[side * 5:side * 5 + 5]
            claimed = {slot["player_id"] for slot in slots}
            open_slots = [slot for slot in side_slots if slot["player_id"] is None and slot["tab_row"]]
            left_over = [p for p in roster["teams"][source]["players"] if p["id"] not in claimed]
            if len(open_slots) == 1 and len(left_over) == 1 and all(
                    slot["tab_row"] for slot in side_slots):
                open_slots[0].update(name=left_over[0]["name"], player_id=left_over[0]["id"],
                                     name_match="elimination")
    if roster and tab is None:
        # Without a Tab read, suggest the roster's names in its current order.
        for index, slot in enumerate(slots):
            if slot["name"] is None:
                player = roster["teams"][teams[index // 5]]["players"][index % 5]
                slot.update(name=player["name"], player_id=player["id"], name_match="roster order")
    return {
        "kind": "hud",
        "slots": slots,
        "board": tab is not None,
        "roster_teams": teams,
        "left_starts_attacking": roster["teams"][teams[0]]["startsAttacking"] if roster else None,
    }


def build_roster(roster, teams, players, left_starts_attacking):
    """A roster in HUD order from reviewed names and agents.

    Players whose name or alias is already in the roster keep their ID and
    other fields. New names get new IDs. Team fields such as `name` follow
    the roster team that the review mapped to each HUD side.
    """
    if sorted(teams) != [0, 1]:
        raise ValueError("Map each HUD side to one roster team")
    if not isinstance(players, list) or len(players) != 10:
        raise ValueError("Review all ten HUD slots before saving")
    known = {}
    for team in roster["teams"]:
        for player in team["players"]:
            for label in (player["name"], *player.get("aliases", [])):
                known.setdefault(normalize(label), player)
    next_id = max(p["id"] for team in roster["teams"] for p in team["players"]) + 1
    result, used = [], set()
    for index, item in enumerate(players):
        if not isinstance(item, dict):
            raise ValueError("Review all ten HUD slots before saving")
        side, slot = ("left", "right")[index // 5], index % 5 + 1
        name = item.get("name").strip() if isinstance(item.get("name"), str) else ""
        agent = item.get("agent")
        if not normalize(name):
            raise ValueError(f"Enter a name for {side} slot {slot}")
        if not isinstance(agent, str) or not agent:
            raise ValueError(f"Select an agent for {side} slot {slot}")
        existing = known.get(normalize(name))
        if existing:
            player = json.loads(json.dumps(existing))
        else:
            player, next_id = {"id": next_id, "name": name, "aliases": []}, next_id + 1
        if player["id"] in used:
            raise ValueError(f"{player['name']} appears in more than one HUD slot")
        used.add(player["id"])
        player["agent"] = agent
        result.append(player)
    updated = json.loads(json.dumps(roster))
    updated["teams"] = []
    for side, source in enumerate(teams):
        team = dict(roster["teams"][source], players=result[side * 5:side * 5 + 5])
        team["startsAttacking"] = bool(left_starts_attacking) == (side == 0)
        updated["teams"].append(team)
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path)
    parser.add_argument("--assets", type=Path, default=project.ASSETS, help="VAL26 public/assets directory")
    parser.add_argument("--roster", type=Path, help="Roster for matching names and keeping player IDs")
    parser.add_argument("--tesseract", default="tesseract",
                        help="Tesseract executable (default: from PATH, or the Windows install folder)")
    parser.add_argument("--language", default="eng")
    args = parser.parse_args()
    try:
        frame = cv2.imread(str(args.image))
        if frame is None:
            raise ValueError(f"Cannot read image: {args.image}")
        roster = load_roster(args.roster)["roster"] if args.roster else None
        result = inspect_hud(frame, PortraitMatcher(args.assets), project.tesseract_executable(args.tesseract),
                             args.language, roster)
        print(json.dumps(result, indent=2, ensure_ascii=True))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, cv2.error, subprocess.TimeoutExpired) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

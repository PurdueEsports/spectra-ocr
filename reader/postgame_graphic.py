"""Render a VALORANT post-game graphic from a roster and completed match."""
import argparse
import ast
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from shutil import copyfileobj
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
import unicodedata
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from uuid import UUID

from reader_relay import load_roster
import project


API = "https://api.henrikdev.xyz/valorant/v4"
GENERATOR = project.POSTGAME_GENERATOR
REPO = project.REPO
OUTPUT = project.POSTGAME_OUTPUT
REGIONS = ("na", "eu", "latam", "br", "ap", "kr")


def canonical(text):
    return unicodedata.normalize("NFKC", text).strip().casefold()


def riot_id(value):
    name, separator, tag = value.rpartition("#")
    if not separator or not name.strip() or not tag.strip() or "#" in name:
        raise ValueError("A lookup Riot ID must include the name and #tag")
    return name.strip(), tag.strip()


def api_key(generator=GENERATOR):
    if key := os.environ.get("HENRIK_API_KEY", "").strip():
        return key

    # Read only the literal Authorization argument from the local CLI.
    try:
        source = ast.parse((generator / "main.py").read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError, UnicodeError):
        raise ValueError("Could not read the local generator's API key. Check its main.py or set HENRIK_API_KEY.") from None
    keys = {
        value.value.strip()
        for call in ast.walk(source)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute) and call.func.attr == "get"
        and isinstance(call.func.value, ast.Name) and call.func.value.id == "requests"
        for argument in call.keywords
        if argument.arg == "headers" and isinstance(argument.value, ast.Dict)
        for header, value in zip(argument.value.keys, argument.value.values)
        if isinstance(header, ast.Constant) and header.value == "Authorization"
        and isinstance(value, ast.Constant) and isinstance(value.value, str)
        and value.value.strip() and "\r" not in value.value and "\n" not in value.value
    }
    if len(keys) != 1:
        raise ValueError("Could not find a single API key in the local generator. Set HENRIK_API_KEY to use your own.")
    return keys.pop()


def roster_assignments(match, roster):
    """Match each HUD team and its ordered players to the match API data."""
    if len(match["players"]) != 10:
        raise ValueError("Match must contain ten players")
    assignments = []
    for team in roster["teams"]:
        matched = []
        for entry in team["players"]:
            identifier = entry.get("riotId")
            if identifier:
                names = {tuple(map(canonical, riot_id(identifier)))}
            else:
                names = {(canonical(alias), None) if "#" not in alias else
                         tuple(map(canonical, riot_id(alias)))
                         for alias in [entry["name"], *entry.get("aliases", [])]}
            candidates = [p for p in match["players"] if
                          (canonical(p["name"]), canonical(p["tag"])) in names or
                          (canonical(p["name"]), None) in names]
            if len(candidates) != 1:
                raise ValueError("Match players do not resolve uniquely to the roster")
            matched.append(candidates[0])
        team_ids = {p["team_id"] for p in matched}
        if len(team_ids) != 1:
            raise ValueError("A roster team spans both match teams")
        assignments.append((team_ids.pop(), matched))
    if ({team_id for team_id, _ in assignments} != {"Red", "Blue"} or
            len({p["puuid"] for _, players in assignments for p in players}) != 10):
        raise ValueError("Match must identify two complete roster teams")
    return assignments


def team_mapping(match, roster):
    return [team_id for team_id, _ in roster_assignments(match, roster)]


def api_get(path, key):
    request = Request(f"{API}/{path}", headers={
        "Accept": "application/json",
        "User-Agent": "SpectraOCR/1.0",
    })
    request.add_unredirected_header("Authorization", key)
    with urlopen(request, timeout=15) as response:
        return json.load(response)["data"]


def final_score(event):
    if event.get("type") != "round_won":
        return None
    score = event["score"]
    if len(score) != 2 or any(type(value) is not int or value < 0 for value in score):
        return None
    if sum(score) != event["completed_round"]:
        return None
    low, high = sorted(score)
    if (high == 13 and low <= 11) or (high >= 14 and high - low == 2):
        return score
    return None


def wait_for_map(relay, expected_map):
    """Wait for a final score in standard regulation or win-by-two overtime."""
    url = urlsplit(relay)
    if url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Use the operator panel's local relay URL")
    print(f"Waiting for a final score on {expected_map} ...", flush=True)
    with urlopen(relay, timeout=30) as response:
        if response.headers.get_content_type() != "text/event-stream":
            raise ValueError("The relay URL did not return an event stream")
        announced_map = None
        for line in response:
            if not line.startswith(b"data: "):
                continue
            event = json.loads(line[6:])
            if event["type"] == "current_map":
                announced_map = event.get("map")
            if announced_map and canonical(announced_map) != canonical(expected_map):
                continue
            score = final_score(event)
            if score:
                return score
    raise ValueError("The relay disconnected before a final score")


def find_match(history, roster, expected_map, score, armed_at, seen):
    matches = []
    for item in history:
        meta = item["metadata"]
        if meta["match_id"] in seen or canonical(meta["map"]["name"]) != canonical(expected_map):
            continue
        started = datetime.fromisoformat(meta["started_at"].replace("Z", "+00:00"))
        if started < armed_at - timedelta(hours=3):
            continue
        try:
            team_ids = team_mapping(item, roster)
        except ValueError:
            continue
        teams = {team["team_id"]: team for team in item["teams"]}
        if ([teams[team_id]["rounds"]["won"] for team_id in team_ids] == score
                and sum(team["won"] is True for team in teams.values()) == 1):
            matches.append(item)
    if len(matches) > 1:
        raise ValueError("More than one match fits the roster, map and score. Use --match-id.")
    return matches[0] if matches else None


def history_path(roster, region, lookup_override):
    entries = [p for team in roster["teams"] for p in team["players"]]
    roster_lookup = next(
        (p.get("riotId") or p["name"] for p in entries if p.get("riotId") or "#" in p["name"]),
        "",
    )
    lookup = (lookup_override or "").strip()
    if lookup.startswith("#"):
        lookup = roster_lookup or entries[0]["name"] + lookup
    elif not lookup:
        lookup = roster_lookup
    name, tag = (quote(part, safe="") for part in riot_id(lookup))
    return f"matches/{region}/pc/{name}/{tag}?mode=custom&size=5"


def recent_match_ids(path, key):
    try:
        history = api_get(path, key)
    except HTTPError as error:
        if error.code != 404:
            raise
        history = []
    return {item["metadata"]["match_id"] for item in history}


def wait_for_stats(path, key, roster, map_name, score, armed_at, seen, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        try:
            match = find_match(api_get(path, key), roster, map_name, score, armed_at, seen)
            if match:
                return match
        except HTTPError as error:
            if error.code not in {404, 429, 500, 502, 503, 504}:
                raise
        except (URLError, TimeoutError):
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("No new match matched the roster, map and final score. Use --match-id or --match-json.")
        time.sleep(min(20, remaining))


def watch(args, roster, key):
    path = history_path(roster, args.region, args.riot_id)
    armed_at = datetime.now(timezone.utc)
    seen = recent_match_ids(path, key)
    score = wait_for_map(args.relay, args.map)
    print(f"Final score {score[0]}–{score[1]}. Waiting for match stats ...", flush=True)
    return wait_for_stats(path, key, roster, args.map, score, armed_at, seen, args.wait)


def replace_file(source, target, attempts=40):
    """Replace target, retrying while Windows reports it open elsewhere.

    The overlay server may be streaming latest.png to vMix; Windows refuses
    to replace a file another process has open.
    """
    for attempt in range(attempts):
        try:
            return source.replace(target)
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)


def publish_latest(archive):
    latest = archive.with_name("latest.png")
    pending = None
    try:
        with NamedTemporaryFile(dir=archive.parent, prefix=".latest-", delete=False) as temp:
            pending = Path(temp.name)
            with archive.open("rb") as source:
                copyfileobj(source, temp)
        replace_file(pending, latest)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def spectra_team_names(group):
    frontend = project.FRONTEND_CHECKOUT
    dist = Path(os.environ.get("SPECTRA_FRONTEND_DIST") or project.FRONTEND_DIST)
    config = dist / "assets/config/config.json"
    result = subprocess.run(
        ["node", str(REPO / "reader/spectra_team_names.cjs"), str(frontend), str(config), group],
        capture_output=True, text=True, encoding="utf-8", timeout=12,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or "Could not read the team names from Spectra")
    return json.loads(result.stdout)


def apply_hangul_fonts(builder, korean_font):
    """Use a Hangul-capable font for Korean names in the generator's name fields."""
    from PIL import ImageFont

    class PlayerNameFont(ImageFont.FreeTypeFont):
        def __init__(self, original, size):
            super().__init__(original.path, original.size)
            self.hangul = ImageFont.truetype(korean_font, size)

        def __deepcopy__(self, memo):
            return self

        def for_text(self, text):
            if any(unicodedata.name(char, "").startswith("HANGUL ") for char in text):
                return self.hangul
            return super()

        def getbbox(self, text, *args, **kwargs):
            return self.for_text(text).getbbox(text, *args, **kwargs)

        def getlength(self, text, *args, **kwargs):
            return self.for_text(text).getlength(text, *args, **kwargs)

        def getmask2(self, text, *args, **kwargs):
            return self.for_text(text).getmask2(text, *args, **kwargs)

    for section, size in (("mvps", 45), ("players", 25)):
        name_label = builder.image_ref_points[section]["text"]["player_name"]
        name_label["font"] = PlayerNameFont(name_label["font"], size)


def render(match, roster, generator, output_dir, *, replace=False, team_names=None):
    assignments = roster_assignments(match, roster)
    match_id = str(UUID(match["metadata"]["match_id"]))
    target = output_dir / f"{match_id}.png"
    if target.is_file() and not replace:
        if not target.with_name("latest.png").is_file():
            publish_latest(target)
        return target

    generator = generator.resolve()
    if not (generator / "main.py").is_file():
        raise ValueError(f"Cannot find the generator checkout at {generator}")
    colors = json.loads((generator / "colors.json").read_text(encoding="utf-8-sig"))
    sys.path.insert(0, str(generator))
    from src.image_builder import Builder
    from src.valorant_manager import Valorant

    if team_names is None:
        team_names = [team.get("name") or colors["team_a" if team["startsAttacking"] else "team_b"]
                      for team in roster["teams"]]
    labels = {team_id: label for (team_id, _), label in zip(assignments, team_names)}
    player_labels = {}
    for (_, matches), team in zip(assignments, roster["teams"]):
        for matched, entry in zip(matches, team["players"]):
            label = entry.get("graphicName", "")
            if not isinstance(label, str):
                raise ValueError("A player's graphicName must be text")
            if label.strip():
                player_labels[matched["puuid"]] = label.strip()
    data = Valorant().load_match_data(match)
    # The generator sorts team headers red/blue separately from the player rows.
    player_rows = {rows[0]["team_id"]: rows for rows in data["players"]}
    data["players"] = [player_rows[team["team_name"]] for team in data["teams"]]
    for team in data["players"]:
        for player in team:
            player["display_name"] = player_labels.get(player["puuid"], player["display_name"])
    # Keep the generator's match statistics and artwork, writing the result here.
    builder = Builder(data, labels["Red"], labels["Blue"],
                      colors["primary"], colors["secondary"], colors["tertiary"])
    korean_font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/malgunbd.ttf"
    if korean_font.is_file():
        apply_hangul_fonts(builder, korean_font)
    builder.draw_header_footer(str(generator / colors["logo"]))
    builder.draw_team_details()
    builder.draw_players()
    output_dir.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output_dir, suffix=".tmp", delete=False) as temp:
        pending = Path(temp.name)
    try:
        builder.img.save(pending, format="PNG")
        replace_file(pending, target)
    finally:
        pending.unlink(missing_ok=True)
    publish_latest(target)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roster", type=Path, default=project.ROSTER)
    parser.add_argument("--generator", type=Path, default=GENERATOR)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--map", help="Watch the relay for the final score of this map")
    source.add_argument("--match-id", type=UUID, help="Fetch an already completed match by its ID")
    source.add_argument("--match-json", type=Path, help="Render saved HenrikDev v4 match JSON offline")
    parser.add_argument("--region", choices=REGIONS, default="na")
    parser.add_argument("--riot-id", help="Lookup Name#Tag or #Tag for the first roster player")
    parser.add_argument("--relay", default="http://127.0.0.1:8765/events")
    parser.add_argument("--wait", type=int, default=300, help="Seconds to wait for stats after the final round")
    parser.add_argument("--replace", action="store_true", help="Regenerate an existing PNG and update the vMix image")
    parser.add_argument("--spectra-group", help="Read both team names from this Spectra group")
    args = parser.parse_args()
    try:
        roster = load_roster(args.roster)["roster"]
        if args.match_json:
            match = json.loads(args.match_json.read_text(encoding="utf-8-sig"))
            match = match.get("data", match)
        else:
            key = api_key(args.generator)
            match = api_get(f"match/{args.region}/{args.match_id}", key) if args.match_id else watch(args, roster, key)
        names = spectra_team_names(args.spectra_group) if args.spectra_group else None
        print(render(match, roster, args.generator, args.output_dir, replace=args.replace, team_names=names).resolve())
    except (ImportError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Post-game graphic: {error}\n")


if __name__ == "__main__":
    main()

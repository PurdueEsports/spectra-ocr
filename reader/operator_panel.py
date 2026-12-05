"""Loopback-only Spectra OCR operator console."""
import argparse
from collections import Counter, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
from urllib.parse import urlsplit
from uuid import UUID

import cv2
import numpy as np

from agent_select import DEFAULT_LAYOUT, PortraitMatcher, inspect_frame, load_layout, update_roster
import postgame_graphic as graphics
from reader_relay import load_roster
from windows_capture import DesktopCapture, dxcam_module


REPO = Path(__file__).resolve().parent.parent
UI = Path(__file__).with_name("operator_ui")
DEFAULTS = {
    "roster": "roster.local.json",
    "assets": "work/Spectra-Frontend-VAL26/public/assets",
    "spike_template": "work/Live-Valorant-Overlay/app/templates/spike_templates/cropped_spike.png",
    "layout": str(DEFAULT_LAYOUT.relative_to(REPO)),
    "tesseract": "tesseract",
    "tesseract_library": r"C:\Program Files\Tesseract-OCR\libtesseract-5.dll" if os.name == "nt" else "",
    "tessdata": r"C:\Program Files\Tesseract-OCR\tessdata" if os.name == "nt" else "",
    "adapter": 0,
    "display": 0,
    "fps": 60,
    "relay_port": 8765,
    "video": "",
    "postgame_enabled": False,
    "postgame_riot_id": "",
    "postgame_region": "na",
    "postgame_group_code": "",
}


def project_path(path):
    return REPO / Path(path).expanduser()


class PostgameJob:
    def __init__(self, roster, config):
        self.roster = roster
        self.region = config["postgame_region"]
        self.lookup = config["postgame_riot_id"]
        self.group_code = config["postgame_group_code"]
        self.started_at = datetime.now(timezone.utc)
        self.ready = Event()
        self.final = None
        self.status = {"message": "Checking match history…"}
        Thread(target=self.run, daemon=True).start()

    def finish(self, map_name, score):
        if self.ready.is_set():
            return False
        self.final = (map_name, score)
        self.ready.set()
        return True

    def cancel_if_unfinished(self):
        self.ready.set()

    def run(self):
        try:
            key = graphics.api_key()
            history = graphics.history_path(self.roster, self.region, self.lookup)
            seen = graphics.recent_match_ids(history, key)
            self.status = {"message": "Waiting for a final score."}
            self.ready.wait()
            if self.final is None:
                self.status = {"message": "Reader stopped before a final score."}
                return
            map_name, score = self.final
            if not map_name:
                raise ValueError("Select the map in Current map before it finishes.")
            self.status = {"message": f"Waiting for {map_name} match stats…"}
            match = graphics.wait_for_stats(history, key, self.roster, map_name, score, self.started_at, seen)
            self.status = {"message": f"Rendering {map_name}…"}
            name = self.render(match)
            self.status = {"message": f"{map_name} graphic ready.", "url": f"/postgame/{name}"}
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
            self.status = {"message": str(error), "error": True}

    def render(self, match):
        graphics.OUTPUT.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, PYTHONUTF8="1")
        dependencies = REPO / "work/postgame-deps"
        if dependencies.is_dir():
            paths = [str(dependencies)]
            if env.get("PYTHONPATH"):
                paths.append(env["PYTHONPATH"])
            env["PYTHONPATH"] = os.pathsep.join(paths)
        with TemporaryDirectory(dir=graphics.OUTPUT) as folder:
            roster_path = Path(folder) / "roster.json"
            match_path = Path(folder) / "match.json"
            roster_path.write_text(json.dumps(self.roster, ensure_ascii=False), encoding="utf-8")
            match_path.write_text(json.dumps(match, ensure_ascii=False), encoding="utf-8")
            command = [
                sys.executable, "-B", str(REPO / "reader/postgame_graphic.py"),
                "--roster", str(roster_path), "--match-json", str(match_path),
                "--output-dir", str(graphics.OUTPUT),
            ]
            if self.group_code:
                command.extend(["--spectra-group", self.group_code])
            result = subprocess.run(
                command,
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
        if result.returncode:
            raise ValueError(result.stderr.strip() or "The post-game renderer exited with an error.")
        return f"{UUID(match['metadata']['match_id'])}.png"


class ReaderSession:
    def __init__(self):
        self.reader = self.relay = None
        self.forwarder = None
        self.relay_port = None
        self.lock = Lock()
        self.relay_input = Lock()
        self.counts = Counter()
        self.logs = deque(maxlen=60)
        self.events = deque(maxlen=12)
        self.last_event = None
        self.board_visible = self.last_score = None
        self.roster = None
        self.stopped_by_operator = False
        self.current_map = None
        self.map_key = None
        self.time_origin = None
        self.postgame = None
        self.latest_postgame = None

    def running(self):
        return self.reader is not None and self.reader.poll() is None

    def relay_running(self):
        return self.relay is not None and self.relay.poll() is None

    def ensure_relay(self, config, current_map):
        """Keep the relay up between reader sessions, so operator messages
        such as the current map reach the overlay while no reader runs."""
        port = config["relay_port"]
        if self.relay_running() and self.relay_port == port:
            return
        if self.running():
            raise ValueError("Stop the reader before changing the relay port")
        self.stop_relay()
        relay_command = [sys.executable, str(REPO / "reader/reader_relay.py"), "--stop-on-eof",
                         "--port", str(port)]
        self.relay = subprocess.Popen(relay_command, env=dict(os.environ, PYTHONUTF8="1"),
                                      stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        self.relay_port = port
        Thread(target=self.collect_logs, args=("relay", self.relay), daemon=True).start()
        if current_map is not None:
            self.send_current_map(current_map)

    def send(self, event):
        relay = self.relay
        if relay is None or relay.poll() is not None:
            return False
        line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self.relay_input:
                if relay.stdin.closed:
                    return False
                relay.stdin.write(line)
                relay.stdin.flush()
        except OSError:
            return False
        return True

    def start(self, config, current_map, *, new_map=False):
        if self.running():
            raise ValueError("A reader session is already running")
        if self.forwarder is not None:
            self.forwarder.join(timeout=3)
            if self.forwarder.is_alive():
                raise ValueError("The previous reader is still finishing. Try again in a moment.")
        paths = {key: project_path(config[key]) for key in ("assets", "spike_template")}
        roster = load_roster(project_path(config["roster"]))
        map_key = None if config["video"] else (
            current_map,
            tuple(tuple((p["id"], p["name"]) for p in team["players"])
                  for team in roster["roster"]["teams"]),
        )
        resume = (not new_map and map_key is not None and map_key == self.map_key
                  and self.relay_running() and config["relay_port"] == self.relay_port)
        time_origin = self.time_origin if resume else time.monotonic()
        command = [sys.executable, str(REPO / "reader/live_broadcast_reader.py")]
        if config["video"]:
            source = project_path(config["video"])
            if not source.is_file():
                raise ValueError("The replay video does not exist")
            command.append(str(source))
        else:
            if os.name != "nt":
                raise ValueError("Desktop capture requires Windows. Use a recording to test on this machine.")
            command += ["--desktop", str(config["display"]), "--adapter", str(config["adapter"]),
                        "--capture-fps", str(config["fps"]), "--time-origin", str(time_origin)]
        command += ["--assets", str(paths["assets"]), "--spike-template", str(paths["spike_template"]),
                    "--round-wins", "--health-bars", "--kill-names"]
        for key in ("tesseract_library", "tessdata"):
            if config[key]:
                command += ["--" + key.replace("_", "-"), str(project_path(config[key]))]
        env = dict(os.environ, PYTHONUTF8="1")
        self.ensure_relay(config, current_map)
        reader = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        # The relay follows a new-map reset with the roster just supplied.
        if not self.send(roster) or (not resume and not self.send({"type": "reader_reset"})):
            self.end(reader)
            raise ValueError("The relay is not accepting events. Check the relay log.")
        self.reader = reader
        self.map_key = map_key
        self.time_origin = time_origin
        with self.lock:
            self.counts.clear()
            self.logs.clear()
            if not resume:
                self.last_score = None
                self.events.clear()
            self.last_event = self.board_visible = None
            self.roster = str(project_path(config["roster"]))
            self.stopped_by_operator = False
            self.current_map = current_map
        self.postgame = (PostgameJob(roster["roster"], config)
                         if config["postgame_enabled"] and not config["video"] else None)
        Thread(target=self.collect_logs, args=("reader", self.reader), daemon=True).start()
        self.forwarder = Thread(target=self.forward, args=(self.reader, self.relay, self.postgame), daemon=True)
        self.forwarder.start()

    def collect_logs(self, label, process):
        with process.stderr as incoming:
            for line in incoming:
                with self.lock:
                    self.logs.append(f"{label} | {line.decode(errors='replace').strip()}")

    def send_current_map(self, name):
        with self.lock:
            self.current_map = name
        return self.send({"type": "current_map", "map": name})

    def forward(self, reader, relay, postgame):
        with reader.stdout as incoming:
            try:
                for line in incoming:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        with self.lock:
                            self.logs.append("reader | skipped invalid JSON output")
                        continue
                    with self.relay_input:
                        relay.stdin.write(line)
                        relay.stdin.flush()
                    kind = event["type"]
                    with self.lock:
                        self.counts[kind] += 1
                        self.last_event = time.monotonic()
                        if kind == "scoreboard_visibility":
                            self.board_visible = event["visible"]
                        if kind in ("round_won", "hud_score"):
                            score = event["score"]
                            if self.last_score is None or all(new >= old for new, old in zip(score, self.last_score)):
                                self.last_score = score
                        if kind == "round_won":
                            if postgame and (score := graphics.final_score(event)):
                                if postgame.finish(self.current_map, score):
                                    self.latest_postgame = postgame
                        if kind == "scoreboard" and self.last_score is None:
                            hud = event["data"]["hud"]
                            score = [hud.get(f"hud_{side}_score", {}).get("value") for side in ("left", "right")]
                            if all(isinstance(value, int) for value in score):
                                self.last_score = score
                        if kind not in ("scoreboard", "approximate_health", "round_clock"):
                            self.events.append({key: event[key] for key in
                                                ("type", "time", "visible", "score", "victim") if key in event})
            except (BrokenPipeError, OSError):
                if reader.poll() is None:
                    reader.terminate()
            finally:
                if postgame:
                    postgame.cancel_if_unfinished()

    @staticmethod
    def end(process):
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def stop(self, operator_requested=True):
        self.stopped_by_operator = operator_requested
        self.end(self.reader)

    def stop_relay(self):
        relay, self.relay, self.relay_port = self.relay, None, None
        if relay is not None:
            with self.relay_input:
                try:
                    relay.stdin.close()
                except OSError:
                    pass
            self.end(relay)

    def status(self):
        with self.lock:
            reader_code = self.reader.poll() if self.reader else None
            relay_code = self.relay.poll() if self.relay else None
            job = self.postgame or self.latest_postgame
            return {
                "running": self.running(),
                "relay_running": self.relay_running(),
                "reader_exit": reader_code,
                "stopped_by_operator": self.stopped_by_operator,
                "relay_exit": relay_code,
                "roster": self.roster,
                "counts": dict(self.counts),
                "last_event_age": round(time.monotonic() - self.last_event, 1) if self.last_event else None,
                "board_visible": self.board_visible,
                "score": self.last_score,
                "events": list(self.events),
                "logs": list(self.logs),
                "postgame": job.status if job else None,
                "postgame_url": self.latest_postgame.status.get("url") if self.latest_postgame else None,
            }


class Operator:
    def __init__(self, workspace):
        self.workspace = workspace
        workspace.mkdir(parents=True, exist_ok=True)
        self.settings = workspace / "settings.json"
        self.map_settings = workspace / "current-map.json"
        self.preview = workspace / "agent-select.png"
        self.session = ReaderSession()
        self.operation = Lock()
        self.review = None
        self.config = {
            **DEFAULTS,
            **(json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.exists() else {}),
        }
        self.current_map = json.loads(self.map_settings.read_text(encoding="utf-8")) if self.map_settings.exists() else None

    def map_options(self):
        maps = project_path(self.config["assets"]) / "maps"
        return sorted(path.stem for path in (maps / "wide").glob("*.webp")
                      if (maps / "tall" / path.name).is_file())

    def map_status(self):
        return {"map": self.current_map, "options": self.map_options()}

    def save_current_map(self, data):
        if not isinstance(data, dict) or "map" not in data:
            raise ValueError("Choose a current map or Use Spectra map")
        name = data["map"]
        if name is not None and name not in self.map_options():
            raise ValueError("Choose a map from the configured VAL26 assets")
        temporary = self.map_settings.with_suffix(".tmp")
        temporary.write_text(json.dumps(name) + "\n", encoding="utf-8")
        temporary.replace(self.map_settings)
        self.current_map = name
        try:
            self.session.ensure_relay(self.config, name)
        except (OSError, ValueError):
            pass
        return {"map": name, "sent": self.session.send_current_map(name)}

    def save_settings(self, data):
        if not isinstance(data, dict) or data.keys() != DEFAULTS.keys():
            raise ValueError("Submit the complete reader settings")
        for key, default in DEFAULTS.items():
            value = data.get(key, default)
            if type(value) is not type(default):
                raise ValueError(f"Invalid setting: {key}")
        if not 1 <= data["relay_port"] <= 65535 or not 1 <= data["fps"] <= 240:
            raise ValueError("Set a valid TCP port and a capture rate between 1 and 240 FPS")
        if min(data["adapter"], data["display"]) < 0:
            raise ValueError("Adapter and display indexes must be nonnegative")
        if data["postgame_region"] not in graphics.REGIONS:
            raise ValueError("Choose a valid post-game match region")
        lookup = data["postgame_riot_id"].strip()
        if lookup:
            graphics.riot_id(f"Player{lookup}" if lookup.startswith("#") else lookup)
        data["postgame_riot_id"] = lookup
        data["postgame_group_code"] = data["postgame_group_code"].strip()
        previous_roster = self.config["roster"]
        self.config = {key: data.get(key, default) for key, default in DEFAULTS.items()}
        if previous_roster != self.config["roster"]:
            self.review = None
        self.settings.write_text(json.dumps(self.config, indent=2) + "\n", encoding="utf-8")
        return self.config

    def check(self):
        results = []

        def check(label, action):
            try:
                results.append({"label": label, "ok": True, "detail": action()})
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, subprocess.TimeoutExpired) as error:
                results.append({"label": label, "ok": False, "detail": str(error)})

        def require_path(key, directory=False):
            path = project_path(self.config[key])
            if not (path.is_dir() if directory else path.is_file()):
                raise ValueError(f"Missing {path}")
            return str(path)

        def tesseract_version():
            executable = self.config["tesseract"]
            executable = shutil.which(executable) or str(project_path(executable))
            result = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=5)
            if result.returncode:
                raise RuntimeError("Tesseract executable returned an error")
            return result.stdout.splitlines()[0]

        def roster_players():
            roster = load_roster(project_path(self.config["roster"]))["roster"]
            return f"{sum(len(team['players']) for team in roster['teams'])} players, 5 per side"

        check("Roster", roster_players)
        if self.config["postgame_enabled"]:
            def postgame_setup():
                graphics.api_key()
                roster = load_roster(project_path(self.config["roster"]))["roster"]
                graphics.history_path(roster, self.config["postgame_region"], self.config["postgame_riot_id"])
                if not (graphics.GENERATOR / "main.py").is_file():
                    raise ValueError(f"Cannot find the generator checkout at {graphics.GENERATOR}")
                return "Match lookup configured"

            check("Post-game graphics", postgame_setup)
        check("Agent assets", lambda: require_path("assets", True))
        check("Spike template", lambda: require_path("spike_template"))
        check("Agent-select layout", lambda: require_path("layout"))
        check("Tesseract executable", tesseract_version)
        if self.config["tesseract_library"]:
            check("Tesseract shared library", lambda: require_path("tesseract_library"))
        if self.config["tessdata"]:
            check("Tesseract language data", lambda: require_path("tessdata", True))
        if self.config["video"]:
            check("Replay video", lambda: require_path("video"))
        else:
            check("Windows desktop capture", lambda: dxcam_module().output_info())
        return results

    def capture(self):
        if self.session.running():
            raise ValueError("Stop the live reader before opening a second desktop capture session")
        self.review = None
        time.sleep(3)
        capture = DesktopCapture(self.config["adapter"], self.config["display"], self.config["fps"])
        try:
            _, frame = capture.read()
        finally:
            capture.release()
        if frame.max() == 0:
            raise ValueError("Capture returned a black frame. Check the selected display.")
        return self.analyze(frame)

    def analyze(self, frame):
        self.review = None
        height, width = frame.shape[:2]
        if not (320 <= width <= 7680 and 180 <= height <= 4320):
            raise ValueError("Choose a full agent-select screenshot between 320×180 and 7680×4320")
        config = self.config
        path = project_path(config["roster"])
        roster = load_roster(path)["roster"]
        layout = load_layout(project_path(config["layout"]))
        matcher = PortraitMatcher(project_path(config["assets"]))
        executable = shutil.which(config["tesseract"]) or str(project_path(config["tesseract"]))
        cards = inspect_frame(frame, layout, matcher, executable, "eng", roster)
        if not cv2.imwrite(str(self.preview), frame):
            raise OSError("Could not save the local screenshot preview")
        self.review = {"cards": cards, "roster": roster, "agents": sorted(matcher.templates),
                       "width": width, "height": height, "preview": f"/capture.png?t={time.time_ns()}"}
        return self.review

    def save_roster(self, assignments):
        if not self.review:
            raise ValueError("Analyze an agent-select screenshot first")
        if not isinstance(assignments, list) or len(assignments) != 10 or any(
            not isinstance(item, dict) for item in assignments
        ):
            raise ValueError("Review all ten slots before saving")
        cards = []
        roster = json.loads(json.dumps(self.review["roster"]))
        for index, (card, assignment) in enumerate(zip(self.review["cards"], assignments)):
            ids = {p["id"] for p in roster["teams"][index // 5]["players"]}
            if type(assignment["player_id"]) is not int or assignment["player_id"] not in ids:
                raise ValueError(f"Select a player from the {card['side']} team for slot {card['select_slot']}")
            if assignment["agent"] not in self.review["agents"]:
                raise ValueError(f"Select an agent for {card['side']} slot {card['select_slot']}")
            cards.append({**card, "player_id": assignment["player_id"], "name_match": "confirmed",
                          "agent": {"value": assignment["agent"]}})
        updated = update_roster(roster, cards, False)
        target = self.workspace / f"roster-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
        with target.open("x", encoding="utf-8") as output:
            json.dump(updated, output, ensure_ascii=False, indent=2)
            output.write("\n")
        self.config["roster"] = str(target)
        self.settings.write_text(json.dumps(self.config, indent=2) + "\n", encoding="utf-8")
        return {"path": str(target), "next_start": True}


def make_handler(panel):
    class Handler(BaseHTTPRequestHandler):
        def content(self, body, kind, status=200):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def json_response(self, data, status=200):
            self.content(json.dumps(data).encode(), "application/json; charset=utf-8", status)

        def local_host(self):
            return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}",
                                                f"localhost:{self.server.server_port}")

        def do_GET(self):
            if not self.local_host():
                self.send_error(403)
                return
            path = urlsplit(self.path).path
            if path == "/api/status":
                self.json_response(panel.session.status())
                return
            if path == "/api/config":
                self.json_response(panel.config)
                return
            if path == "/api/current-map":
                self.json_response(panel.map_status())
                return
            if path.startswith("/postgame/") and path.endswith(".png"):
                try:
                    match_id = UUID(path.removeprefix("/postgame/").removesuffix(".png"))
                except ValueError:
                    self.send_error(404)
                    return
                graphic = graphics.OUTPUT / f"{match_id}.png"
                if graphic.is_file():
                    self.content(graphic.read_bytes(), "image/png")
                else:
                    self.send_error(404)
                return
            static = {
                "/": (UI / "index.html", "text/html; charset=utf-8"),
                "/panel.css": (UI / "panel.css", "text/css; charset=utf-8"),
                "/panel.js": (UI / "panel.js", "text/javascript; charset=utf-8"),
                "/capture.png": (panel.preview, "image/png"),
            }
            item = static.get(path)
            if item and item[0].is_file():
                self.content(item[0].read_bytes(), item[1])
            else:
                self.send_error(404)

        def do_POST(self):
            origin = self.headers.get("Origin")
            if not self.local_host() or origin != f"http://{self.headers.get('Host')}":
                self.send_error(403)
                return
            path = urlsplit(self.path).path
            if not panel.operation.acquire(blocking=False):
                self.json_response({"error": "Another operator action is still running"}, 409)
                return
            try:
                if path == "/api/upload":
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 < size <= 24 * 1024 * 1024:
                        raise ValueError("Choose a PNG or JPEG screenshot up to 24 MB")
                    image = self.rfile.read(size)
                    if not (image.startswith(b"\x89PNG\r\n\x1a\n") or image.startswith(b"\xff\xd8\xff")):
                        raise ValueError("Choose a PNG or JPEG screenshot")
                    frame = cv2.imdecode(np.frombuffer(image, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        raise ValueError("Could not decode the screenshot")
                    self.json_response(panel.analyze(frame))
                    return
                size = int(self.headers.get("Content-Length", 0))
                if not 0 <= size <= 65536 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected a small JSON request")
                data = json.loads(self.rfile.read(size)) if size else {}
                if path == "/api/config":
                    self.json_response(panel.save_settings(data))
                elif path == "/api/current-map":
                    self.json_response(panel.save_current_map(data))
                elif path == "/api/check":
                    self.json_response(panel.check())
                elif path == "/api/capture":
                    self.json_response(panel.capture())
                elif path == "/api/roster":
                    self.json_response(panel.save_roster(data))
                elif path == "/api/start":
                    if not isinstance(data, dict):
                        raise ValueError("Expected reader start settings")
                    panel.session.start(panel.config, panel.current_map, new_map=data.get("new_map") is True)
                    self.json_response(panel.session.status())
                elif path == "/api/stop":
                    panel.session.stop()
                    self.json_response(panel.session.status())
                else:
                    self.send_error(404)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, cv2.error,
                    subprocess.TimeoutExpired) as error:
                self.json_response({"error": str(error)}, 400)
            finally:
                panel.operation.release()

        def log_message(self, *_args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--workspace", type=Path, default=REPO / "captures/operator")
    args = parser.parse_args()
    panel = Operator(args.workspace.resolve())
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(panel))
    try:
        panel.session.ensure_relay(panel.config, panel.current_map)
    except OSError as error:
        print(f"Could not start the relay: {error}", file=sys.stderr, flush=True)
    print(f"Spectra OCR operator panel at http://127.0.0.1:{server.server_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        panel.session.stop()
        panel.session.stop_relay()


if __name__ == "__main__":
    main()

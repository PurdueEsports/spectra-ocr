"""Spectra OCR operator panel.

One process for show day: the loopback operator console, the reader
subprocess, the event relay, and the LAN server that vMix loads the overlay,
reader events and post-game graphic from.
"""
import argparse
from collections import Counter, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
import ipaddress
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
import time
from urllib.parse import parse_qs, quote, urlsplit
from uuid import UUID

import cv2
import numpy as np

from agent_select import DEFAULT_LAYOUT, PortraitMatcher, inspect_frame, load_layout, update_roster
from hud_roster import build_roster, inspect_hud
from overlay_server import OverlayServer, bind_address
import postgame_graphic as graphics
import project
from reader_relay import ExclusiveServer, LiveFeed, load_roster, make_handler as relay_handler
from windows_capture import DesktopCapture, dxcam_module


REPO = project.REPO
UI = Path(__file__).with_name("operator_ui")


def relative(path):
    return str(path.relative_to(REPO)).replace("\\", "/")


DEFAULTS = {
    "roster": relative(project.ROSTER),
    "assets": relative(project.ASSETS),
    "spike_template": relative(project.SPIKE_TEMPLATE),
    "layout": relative(DEFAULT_LAYOUT),
    "tesseract": "tesseract",
    "tesseract_library": str(project.WINDOWS_TESSERACT / "libtesseract-5.dll") if os.name == "nt" else "",
    "tessdata": str(project.WINDOWS_TESSERACT / "tessdata") if os.name == "nt" else "",
    "adapter": 0,
    "display": 0,
    "fps": 60,
    "relay_port": project.RELAY_PORT,
    "lan_ip": "",
    "overlay_port": project.OVERLAY_PORT,
    "frontend_dist": relative(project.FRONTEND_DIST),
    "video": "",
    "postgame_enabled": False,
    "postgame_riot_id": "",
    "postgame_region": "na",
    "postgame_group_code": "",
    "postgame_generator": relative(project.POSTGAME_GENERATOR),
}
# Settings that name files or programs the panel opens or runs, or that move its
# servers. The panel accepts other requests from any host, but only a browser on
# this PC may change these.
LOCAL_SETTINGS = frozenset({
    "roster", "assets", "spike_template", "layout", "tesseract", "tesseract_library", "tessdata",
    "relay_port", "lan_ip", "overlay_port", "frontend_dist", "video", "postgame_generator",
})


def project_path(path):
    return REPO / Path(path).expanduser()


def tesseract_executable(config):
    name = config["tesseract"]
    library = project_path(config["tesseract_library"]) if config["tesseract_library"] else None
    found = project.tesseract_executable(name, library)
    return found if found != name else str(project_path(name))


def roster_key(roster):
    return tuple(tuple((p["id"], p["name"]) for p in team["players"]) for team in roster["teams"])


class PostgameJob:
    def __init__(self, roster, config):
        self.roster = roster
        self.region = config["postgame_region"]
        self.lookup = config["postgame_riot_id"]
        self.group_code = config["postgame_group_code"]
        self.generator = project_path(config["postgame_generator"])
        self.frontend_dist = project_path(config["frontend_dist"])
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
            key = graphics.api_key(self.generator)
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
        env = dict(os.environ, PYTHONUTF8="1", SPECTRA_FRONTEND_DIST=str(self.frontend_dist))
        with TemporaryDirectory(dir=graphics.OUTPUT) as folder:
            roster_path = Path(folder) / "roster.json"
            match_path = Path(folder) / "match.json"
            roster_path.write_text(json.dumps(self.roster, ensure_ascii=False), encoding="utf-8")
            match_path.write_text(json.dumps(match, ensure_ascii=False), encoding="utf-8")
            command = [
                sys.executable, "-B", str(REPO / "reader/postgame_graphic.py"),
                "--roster", str(roster_path), "--match-json", str(match_path),
                "--output-dir", str(graphics.OUTPUT), "--generator", str(self.generator),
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
    """The reader subprocess and the relay feed it publishes to.

    The feed lives as long as the panel, so the overlay keeps its score,
    stats and map override between reader sessions.
    """

    def __init__(self, recordings=None):
        self.recordings = recordings
        self.record_events = self.record_log = None
        self.reader = None
        self.forwarder = None
        self.feed = LiveFeed()
        self.relay = None
        self.relay_port = None
        self.relay_error = None
        self.lock = Lock()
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
        return self.relay is not None

    def log(self, label, message):
        with self.lock:
            self.logs.append(f"{label} | {message}")
            if self.record_log:
                stamp = datetime.now().isoformat(timespec="milliseconds")
                self.record_log.write(f"{stamp} {time.monotonic():.3f} {label} | {message}\n")

    def open_recording(self, command, config, current_map, resume):
        """Save this session's reader output and logs for later review.

        events.jsonl holds the reader's stdout exactly, so it can be served
        with `reader_relay.py --replay`. session.log holds reader stderr and
        operator actions with wall-clock and monotonic timestamps.
        """
        self.close_recording()
        if self.recordings is None:
            return None
        folder = self.recordings / datetime.now().strftime("%Y%m%d-%H%M%S")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "session.json").write_text(json.dumps({
            "started": datetime.now().isoformat(timespec="milliseconds"),
            "monotonic": time.monotonic(),
            "current_map": current_map,
            "resume": resume,
            "command": [str(part) for part in command],
            "config": config,
        }, indent=2), encoding="utf-8")
        roster = project_path(config["roster"])
        if roster.is_file():
            (folder / "roster.json").write_bytes(roster.read_bytes())
        events = open(folder / "events.jsonl", "wb")
        log = open(folder / "session.log", "w", encoding="utf-8", newline="\n", buffering=1)
        with self.lock:
            self.record_events, self.record_log = events, log
        return events

    def close_recording(self, events=None):
        with self.lock:
            if events is not None and events is not self.record_events:
                events.close()
                return
            events, log = self.record_events, self.record_log
            self.record_events = self.record_log = None
        for handle in (events, log):
            if handle:
                handle.close()

    def ensure_relay(self, config):
        """Serve the feed on the relay port for curl checks, the demo and post-game lookups.

        The LAN overlay server reads the same feed directly, so a port clash
        here doesn't stop the overlay.
        """
        port = config["relay_port"]
        if self.relay is not None and self.relay_port == port:
            return
        self.stop_relay()
        self.relay_port = port
        try:
            self.relay = ExclusiveServer((project.BIND_HOST, port), relay_handler(self.feed))
        except OSError as error:
            self.relay_error = f"Could not listen on {project.BIND_HOST}:{port}: {error.strerror or error}"
            self.log("relay", self.relay_error)
            return
        self.relay_error = None
        Thread(target=self.relay.serve_forever, daemon=True).start()
        self.log("relay", f"Listening at {self.relay_url()}")

    def relay_url(self):
        if self.relay is None:
            return None
        return f"http://{project.url_host(project.BIND_HOST)}:{self.relay_port}/events"

    def send(self, event):
        self.feed.publish(event)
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
        map_key = None if config["video"] else (current_map, roster_key(roster["roster"]))
        resume = not new_map and map_key is not None and map_key == self.map_key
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
        self.ensure_relay(config)
        # On Windows, a separate process group lets end() send CTRL_BREAK to the
        # reader alone, so it can release the capture instead of being killed.
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        reader = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **group)
        try:
            recording = self.open_recording(command, config, current_map, resume)
        except OSError as error:
            recording = None
            self.log("panel", f"Could not save this session: {error}")
        # Subscribers receive this roster after the reset, and after any later reset.
        self.send(roster)
        if not resume:
            self.send({"type": "reader_reset"})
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
        errors = Thread(target=self.collect_logs, args=("reader", self.reader), daemon=True)
        errors.start()
        if recording:
            self.log("panel", f"Saving this session to {Path(recording.name).parent}")
        self.forwarder = Thread(target=self.forward, args=(self.reader, self.postgame, recording, errors),
                                daemon=True)
        self.forwarder.start()

    def collect_logs(self, label, process):
        with process.stderr as incoming:
            for line in incoming:
                self.log(label, line.decode(errors="replace").strip())

    def send_current_map(self, name):
        with self.lock:
            self.current_map = name
        self.log("operator", f"current map: {name}")
        return self.send({"type": "current_map", "map": name})

    def apply_roster(self, roster, path):
        """Send a corrected roster to the overlay now, keeping this map's stats.

        The overlay replaces its roster without a reset. The map key follows
        the new roster, so restarting the reader still resumes this map.
        """
        with self.lock:
            if self.map_key is not None:
                self.map_key = (self.map_key[0], roster_key(roster))
            if self.roster is not None:
                self.roster = str(path)
        if self.postgame is not None:
            self.postgame.roster = roster
        self.log("operator", f"applied roster {Path(path).name}")
        return self.send({"type": "roster", "roster": roster})

    def forward(self, reader, postgame, recording=None, errors=None):
        with reader.stdout as incoming:
            try:
                for line in incoming:
                    try:
                        event = json.loads(line)
                    except ValueError:
                        event = None
                    if not isinstance(event, dict) or "type" not in event:
                        self.log("reader", "skipped invalid JSON output")
                        continue
                    if recording:
                        try:
                            recording.write(line if line.endswith(b"\n") else line + b"\n")
                            recording.flush()
                        except (OSError, ValueError):
                            recording = None
                    self.feed.publish(event)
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
                                                ("type", "time", "visible", "score", "attacker", "victim") if key in event})
            except OSError:
                self.end(reader)
            finally:
                if postgame:
                    postgame.cancel_if_unfinished()
                code = reader.wait()
                if errors:
                    errors.join(timeout=2)  # keep a final traceback in the session log
                self.log("panel", f"Reader exited with code {code}")
                if recording:
                    self.close_recording(recording)

    @staticmethod
    def end(process):
        if process is not None and process.poll() is None:
            # terminate() is a hard kill on Windows; CTRL_BREAK lets the
            # reader run its cleanup first.
            try:
                if os.name == "nt":
                    process.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    process.terminate()
            except OSError:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def stop(self, operator_requested=True):
        self.stopped_by_operator = operator_requested
        if operator_requested and self.running():
            self.log("operator", "stopped the reader")
        self.end(self.reader)

    def stop_relay(self):
        relay, self.relay, self.relay_port = self.relay, None, None
        if relay is not None:
            relay.shutdown()
            relay.server_close()

    def status(self):
        with self.lock:
            reader_code = self.reader.poll() if self.reader else None
            job = self.postgame or self.latest_postgame
            return {
                "running": self.running(),
                "relay_running": self.relay_running(),
                "relay_port": self.relay_port,
                "relay_error": self.relay_error,
                "relay_url": self.relay_url(),
                "clients": len(self.feed.subscribers),
                "reader_exit": reader_code,
                "stopped_by_operator": self.stopped_by_operator,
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
        self.session = ReaderSession(workspace / "sessions")
        self.operation = Lock()
        self.review = None
        saved = json.loads(self.settings.read_text(encoding="utf-8")) if self.settings.exists() else {}
        # Ignore settings from older versions so the form always matches DEFAULTS.
        self.config = {key: saved.get(key, default) for key, default in DEFAULTS.items()}
        self.current_map = json.loads(self.map_settings.read_text(encoding="utf-8")) if self.map_settings.exists() else None
        if self.current_map is not None:
            self.session.send_current_map(self.current_map)
        self.overlay = OverlayServer(self.session.feed, project.POSTGAME_PAGE, graphics.OUTPUT)

    def apply_servers(self):
        self.session.ensure_relay(self.config)
        self.overlay.apply(self.config["lan_ip"], self.config["overlay_port"],
                           project_path(self.config["frontend_dist"]))

    def close(self):
        self.session.stop()
        self.session.stop_relay()
        self.overlay.stop()

    def status(self):
        overlay = self.overlay.status()
        if overlay["url"]:
            group = self.config["postgame_group_code"] or "YOUR_GROUP"
            overlay["match"] = f"{overlay['url']}/overlay?groupCode={quote(group)}&reader=%2Fevents"
            overlay["postgame"] = f"{overlay['url']}/postgame"
        return {**self.session.status(), "overlay": overlay}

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
        return {"map": name, "sent": self.session.send_current_map(name)}

    def save_settings(self, data, local=True):
        if not isinstance(data, dict) or data.keys() != DEFAULTS.keys():
            raise ValueError("Submit the complete reader settings")
        for key, default in DEFAULTS.items():
            value = data.get(key, default)
            if type(value) is not type(default):
                raise ValueError(f"Invalid setting: {key}")
        if not 1 <= data["relay_port"] <= 65535 or not 1 <= data["fps"] <= 240:
            raise ValueError("Set a valid TCP port and a capture rate between 1 and 240 FPS")
        if not 1 <= data["overlay_port"] <= 65535 or data["overlay_port"] == data["relay_port"]:
            raise ValueError("Set an overlay port between 1 and 65535 that differs from the relay port")
        try:
            data["lan_ip"] = data["lan_ip"].strip()
            bind_address(data["lan_ip"])
        except ValueError:
            raise ValueError("Enter this PC's LAN IP address, such as 192.168.1.50, "
                             "or leave it blank to listen on every interface") from None
        if min(data["adapter"], data["display"]) < 0:
            raise ValueError("Adapter and display indexes must be nonnegative")
        if data["postgame_region"] not in graphics.REGIONS:
            raise ValueError("Choose a valid post-game match region")
        lookup = data["postgame_riot_id"].strip()
        if lookup:
            graphics.riot_id(f"Player{lookup}" if lookup.startswith("#") else lookup)
        data["postgame_riot_id"] = lookup
        data["postgame_group_code"] = data["postgame_group_code"].strip()
        if not local:
            locked = sorted(key for key in LOCAL_SETTINGS if data[key] != self.config[key])
            if locked:
                raise PermissionError("Paths and server settings can only be changed on the reader PC: "
                                      + ", ".join(locked))
        previous_roster = self.config["roster"]
        self.config = {key: data.get(key, default) for key, default in DEFAULTS.items()}
        if previous_roster != self.config["roster"]:
            self.review = None
        self.settings.write_text(json.dumps(self.config, indent=2) + "\n", encoding="utf-8")
        self.apply_servers()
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
            executable = tesseract_executable(self.config)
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
                generator = project_path(self.config["postgame_generator"])
                graphics.api_key(generator)
                roster = load_roster(project_path(self.config["roster"]))["roster"]
                graphics.history_path(roster, self.config["postgame_region"], self.config["postgame_riot_id"])
                if not (generator / "main.py").is_file():
                    raise ValueError(f"Cannot find the generator checkout at {generator}")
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

        def overlay_build():
            ok, detail = project.frontend_build_status(project_path(self.config["frontend_dist"]))
            if not ok:
                raise ValueError(detail)
            return detail

        def overlay_server():
            status = self.overlay.status()
            if not status["running"]:
                raise ValueError(status["error"] or "Not running")
            if status["url"].startswith("http://127.0.0.1"):
                return f"{status['url']} (this PC only; set the LAN IP for vMix)"
            return status["url"]

        def spectra_endpoint():
            path = project_path(self.config["frontend_dist"]) / "assets/config/config.json"
            endpoint = json.loads(path.read_text(encoding="utf-8-sig")).get("serverEndpoint")
            if not endpoint:
                raise ValueError(f"Set serverEndpoint in {path}")
            return endpoint

        check("Overlay build", overlay_build)
        check("Overlay server", overlay_server)
        check("Spectra server", spectra_endpoint)
        return results

    def capture(self, screen="agent_select"):
        if self.session.running():
            raise ValueError("Stop the live reader before opening a second desktop capture session, "
                             "or load a screenshot instead")
        self.review = None
        time.sleep(3)
        capture = DesktopCapture(self.config["adapter"], self.config["display"], self.config["fps"])
        try:
            _, frame = capture.read()
        finally:
            capture.release()
        if frame.max() == 0:
            raise ValueError("Capture returned a black frame. Check the selected display.")
        return self.analyze(frame, screen)

    def analyze(self, frame, screen="agent_select"):
        self.review = None
        if screen not in ("agent_select", "hud"):
            raise ValueError("Choose agent select or the in-game Tab board")
        height, width = frame.shape[:2]
        if not (320 <= width <= 7680 and 180 <= height <= 4320):
            raise ValueError("Choose a full game screenshot between 320×180 and 7680×4320")
        config = self.config
        path = project_path(config["roster"])
        roster = load_roster(path)["roster"]
        matcher = PortraitMatcher(project_path(config["assets"]))
        executable = tesseract_executable(config)
        if screen == "hud":
            result = inspect_hud(frame, matcher, executable, "eng", roster)
        else:
            layout = load_layout(project_path(config["layout"]))
            result = {"kind": "agent_select", "cards": inspect_frame(frame, layout, matcher, executable, "eng", roster)}
        if not cv2.imwrite(str(self.preview), frame):
            raise OSError("Could not save the local screenshot preview")
        self.review = {**result, "roster": roster, "agents": sorted(matcher.templates),
                       "width": width, "height": height, "preview": f"/capture.png?t={time.time_ns()}"}
        return self.review

    def write_roster(self, updated):
        target = self.workspace / f"roster-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.json"
        with target.open("x", encoding="utf-8") as output:
            json.dump(updated, output, ensure_ascii=False, indent=2)
            output.write("\n")
        try:
            load_roster(target)
        except (ValueError, KeyError, TypeError):
            target.unlink()
            raise
        self.config["roster"] = str(target)
        self.settings.write_text(json.dumps(self.config, indent=2) + "\n", encoding="utf-8")
        return target

    def save_roster(self, assignments):
        if not self.review:
            raise ValueError("Analyze a screenshot first")
        if self.review["kind"] == "hud":
            return self.save_hud_roster(assignments)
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
        target = self.write_roster(updated)
        return {"path": str(target), "next_start": True}

    def save_hud_roster(self, data):
        """Save a roster read in game and send it to the overlay right away."""
        if not isinstance(data, dict):
            raise ValueError("Review all ten HUD slots before saving")
        players = data.get("players")
        if isinstance(players, list) and any(
            isinstance(p, dict) and p.get("agent") not in self.review["agents"] for p in players
        ):
            raise ValueError("Select an agent for every HUD slot")
        teams = data.get("roster_teams")
        if teams not in ([0, 1], [1, 0]):
            raise ValueError("Choose which roster team is on the left of the HUD")
        if not isinstance(data.get("left_starts_attacking"), bool):
            raise ValueError("Choose the side the left team started on")
        updated = build_roster(self.review["roster"], teams, players, data["left_starts_attacking"])
        target = self.write_roster(updated)
        self.session.apply_roster(updated, target)
        return {"path": str(target), "next_start": False}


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

        def local_client(self):
            """True when the request comes from this PC, judged by the socket, not headers."""
            return ipaddress.ip_address(self.client_address[0]).is_loopback

        def status(self):
            return {**panel.status(), "local": self.local_client(), "local_settings": sorted(LOCAL_SETTINGS)}

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/status":
                self.json_response(self.status())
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
            # Any host may use the panel, but only from the panel's own page,
            # so another website open in the operator's browser can't post here.
            origin = self.headers.get("Origin")
            if origin != f"http://{self.headers.get('Host')}":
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
                    self.json_response(panel.analyze(frame, parse_qs(urlsplit(self.path).query).get(
                        "screen", ["agent_select"])[0]))
                    return
                size = int(self.headers.get("Content-Length", 0))
                if not 0 <= size <= 65536 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected a small JSON request")
                data = json.loads(self.rfile.read(size)) if size else {}
                if path == "/api/config":
                    self.json_response(panel.save_settings(data, local=self.local_client()))
                elif path == "/api/current-map":
                    self.json_response(panel.save_current_map(data))
                elif path == "/api/check":
                    self.json_response(panel.check())
                elif path == "/api/capture":
                    self.json_response(panel.capture(data.get("screen", "agent_select")
                                                     if isinstance(data, dict) else "agent_select"))
                elif path == "/api/roster":
                    self.json_response(panel.save_roster(data))
                elif path == "/api/start":
                    if not isinstance(data, dict):
                        raise ValueError("Expected reader start settings")
                    panel.session.start(panel.config, panel.current_map, new_map=data.get("new_map") is True)
                    self.json_response(self.status())
                elif path == "/api/stop":
                    panel.session.stop()
                    self.json_response(self.status())
                else:
                    self.send_error(404)
            except PermissionError as error:
                self.json_response({"error": str(error)}, 403)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, cv2.error,
                    subprocess.TimeoutExpired) as error:
                self.json_response({"error": str(error)}, 400)
            finally:
                panel.operation.release()

        def log_message(self, *_args):
            pass

    return Handler


def print_check(panel):
    """Run the panel's setup check from a terminal, briefly opening its servers."""
    panel.apply_servers()
    try:
        results = panel.check()
        relay_error = panel.session.relay_error
    finally:
        panel.close()
    if relay_error:
        results.append({"label": "Relay port", "ok": False, "detail": relay_error})
    for result in results:
        print(f"  [{'ok' if result['ok'] else 'FAIL'}] {result['label']}: {result['detail']}", flush=True)
    port_clash = ("in use", "address already", "only one usage")  # Linux/macOS, Windows
    if any(clash in str(result["detail"]).lower() for result in results if not result["ok"]
           for clash in port_clash):
        print("  A port in use may just mean the panel is already running.", flush=True)
    return 0 if all(result["ok"] for result in results) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=project.PANEL_PORT)
    parser.add_argument("--workspace", type=Path, default=project.OPERATOR_WORKSPACE)
    parser.add_argument("--open", action="store_true", help="open the panel in the default browser")
    parser.add_argument("--check", action="store_true", help="print the setup check and exit")
    args = parser.parse_args()
    panel = Operator(args.workspace.resolve())
    if args.check:
        sys.exit(print_check(panel))
    try:
        server = ExclusiveServer((project.BIND_HOST, args.port), make_handler(panel))
    except OSError as error:
        sys.exit(f"Could not open the operator panel on {project.BIND_HOST}:{args.port}: "
                 f"{error.strerror or error}. Is another panel already running?")
    panel.apply_servers()
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Operator panel:  {url}  (network: "
          f"http://{project.url_host(project.BIND_HOST)}:{server.server_port}/)", flush=True)
    status = panel.status()
    if status["relay_error"]:
        print(f"Relay:           {status['relay_error']}", file=sys.stderr, flush=True)
    else:
        print(f"Relay:           {status['relay_url']}", flush=True)
    overlay = status["overlay"]
    if overlay["url"]:
        print(f"vMix overlay:    {overlay['match']}", flush=True)
        print(f"vMix post-game:  {overlay['postgame']}", flush=True)
    else:
        print(f"Overlay server:  {overlay['error']}", file=sys.stderr, flush=True)
    print("Press Ctrl+C to stop.", flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        panel.close()


if __name__ == "__main__":
    main()

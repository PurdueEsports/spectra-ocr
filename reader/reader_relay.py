"""Serve the observer reader's newline-delimited JSON as an EventSource."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import socket
import sys
import threading
import time

import project


class ExclusiveServer(ThreadingHTTPServer):
    """A threaded HTTP server that fails if another program holds the port.

    On Windows, SO_REUSEADDR lets a second socket share a port that is in use,
    so a clash with a second panel or another server would go unnoticed.
    """

    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def load_roster(path):
    if path is None:
        return None
    roster = json.loads(path.read_text(encoding="utf-8"))
    teams = roster["teams"]
    if len(teams) != 2 or sum(t["startsAttacking"] is True for t in teams) != 1:
        raise ValueError("The roster needs two HUD teams, exactly one starting on attack")
    players = [player for team in teams for player in team["players"]]
    if any(len(team["players"]) != 5 for team in teams) or len({p["id"] for p in players}) != 10:
        raise ValueError("The roster needs five ordered HUD slots per team with distinct IDs")
    for p in players:
        if type(p["id"]) is not int or not all(isinstance(p[key], str) and p[key] for key in ("name", "agent")):
            raise ValueError("Roster players require a numeric ID, name and internal agent name")
        if not isinstance(p.get("aliases", []), list) or not all(isinstance(a, str) for a in p.get("aliases", [])):
            raise ValueError("Roster aliases must be a list of strings")
    return {"type": "roster", "roster": roster}


class LiveFeed:
    def __init__(self, roster=None):
        self.mutex = threading.Lock()
        self.subscribers = set()
        self.latest = {}
        self.sequence = 0
        # A roster message on stdin replaces the startup roster, so a relay
        # that outlives one reader session can serve the next match's roster.
        self.roster = roster

    def publish(self, event):
        with self.mutex:
            self.sequence += 1
            kind = event.get("type")
            if kind == "roster":
                self.roster = event
            if kind in ("scoreboard", "approximate_health", "round_won", "hud_score", "round_clock", "current_map",
                        "spike_carrier", "hud_alive"):
                self.latest[kind] = self.sequence, event
            elif kind in ("spike_planted", "planted_indicator_cleared"):
                self.latest["spike"] = self.sequence, event
            elif kind == "reader_reset":
                current_map = self.latest.get("current_map")
                self.latest.clear()
                if current_map is not None:
                    self.latest["current_map"] = current_map
            for subscriber in list(self.subscribers):
                try:
                    subscriber.put_nowait(event)
                except queue.Full:
                    self.subscribers.discard(subscriber)
                    while True:
                        try:
                            subscriber.get_nowait()
                        except queue.Empty:
                            break
                    subscriber.put_nowait(None)

    def subscribe(self):
        subscriber = queue.Queue(maxsize=128)
        with self.mutex:
            # The handler follows each reset with the current roster.
            subscriber.put_nowait({"type": "reader_reset"})
            for _, event in sorted(self.latest.values()):
                subscriber.put_nowait(event)
            self.subscribers.add(subscriber)
        return subscriber

    def unsubscribe(self, subscriber):
        with self.mutex:
            self.subscribers.discard(subscriber)

    def read_stdin(self):
        for line in sys.stdin:
            try:
                self.publish(json.loads(line))
            except (ValueError, AttributeError):
                print("Skipped invalid reader input", file=sys.stderr)
        self.publish({"type": "reader_reset"})


def write_event(wfile, event):
    wfile.write(("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode())
    wfile.flush()


def send_stream_headers(handler, origin=None):
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    if origin:
        handler.send_header("Access-Control-Allow-Origin", origin)
    handler.send_header("X-Accel-Buffering", "no")
    handler.end_headers()


def stream_live(wfile, feed, keepalive=10):
    """Send the cached state, then live events, until the client disconnects."""
    subscriber = feed.subscribe()
    try:
        while True:
            try:
                event = subscriber.get(timeout=keepalive)
            except queue.Empty:
                wfile.write(b": keepalive\n\n")
                wfile.flush()
                continue
            if event is None:
                return
            write_event(wfile, event)
            if event.get("type") == "reader_reset" and feed.roster:
                write_event(wfile, feed.roster)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass
    finally:
        feed.unsubscribe(subscriber)


def stream_replay(wfile, replay, roster=None, speed=1.0, keepalive=10):
    """Play a recorded event list from the start, timed by capture time."""
    try:
        write_event(wfile, {"type": "reader_reset"})
        if roster:
            write_event(wfile, roster)
        start = time.monotonic()
        for event in replay:
            time.sleep(max(0, start + event["time"] / speed - time.monotonic()))
            write_event(wfile, event)
        while True:
            time.sleep(keepalive)
            wfile.write(b": keepalive\n\n")
            wfile.flush()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass


def load_replay(path, clip=None):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    clips = {row.get("clip") for row in rows}
    if len(clips) > 1 and not clip:
        raise ValueError("--clip is required for a combined replay")
    replay = sorted((row for row in rows if not clip or row.get("clip") == clip), key=lambda row: row["time"])
    if not replay:
        raise ValueError("No events found for this replay selection")
    return replay


def make_handler(feed=None, replay=None, roster=None, speed=1.0, origin="*"):
    """Serve /events from a live feed, or from a replay for each connection."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/events":
                self.send_error(404)
                return
            send_stream_headers(self, origin)
            if replay is not None:
                stream_replay(self.wfile, replay, roster, speed)
            else:
                stream_live(self.wfile, feed)

        def log_message(self, *_args):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=project.BIND_HOST,
                        help="address to listen on (default: every interface; 127.0.0.1 for this PC only)")
    parser.add_argument("--port", type=int, default=project.RELAY_PORT)
    parser.add_argument("--origin", default="*", help="Allowed frontend origin")
    parser.add_argument("--roster", type=Path, help="Optional ordered ten-player roster JSON")
    parser.add_argument("--replay", type=Path, help="Replay a JSONL file per connection instead of reading stdin")
    parser.add_argument("--clip", help="Select a clip from a combined replay")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--stop-on-eof", action="store_true", help="Exit when the live reader closes stdin")
    args = parser.parse_args()
    if args.speed <= 0:
        parser.error("--speed must be positive")
    try:
        roster = load_roster(args.roster)
        replay = load_replay(args.replay, args.clip) if args.replay else None
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))
    feed = LiveFeed(roster)
    handler = make_handler(feed, replay, roster, args.speed, args.origin)
    server = ExclusiveServer((args.host, args.port), handler)
    if replay is None:
        def run_live():
            feed.read_stdin()
            if args.stop_on_eof:
                server.shutdown()

        threading.Thread(target=run_live, daemon=True).start()
    try:
        print(f"Observer relay listening at http://{project.url_host(args.host)}:{args.port}/events",
              file=sys.stderr)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

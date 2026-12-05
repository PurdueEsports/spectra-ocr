"""Serve the observer reader's newline-delimited JSON as a local EventSource."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
import sys
import threading
import time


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
            if kind in ("scoreboard", "approximate_health", "round_won", "hud_score", "round_clock", "current_map"):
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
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
        replay = None
        if args.replay:
            rows = [json.loads(line) for line in args.replay.read_text(encoding="utf-8").splitlines() if line.strip()]
            clips = {row.get("clip") for row in rows}
            if len(clips) > 1 and not args.clip:
                parser.error("--clip is required for a combined replay")
            replay = sorted((row for row in rows if not args.clip or row.get("clip") == args.clip),
                            key=lambda row: row["time"])
            if not replay:
                parser.error("No events found for this replay selection")
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.error(str(error))
    feed = LiveFeed(roster)

    class Handler(BaseHTTPRequestHandler):
        def write_event(self, event):
            self.wfile.write(("data: " + json.dumps(event, ensure_ascii=False) + "\n\n").encode())
            self.wfile.flush()

        def do_GET(self):
            if self.path != "/events":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", args.origin)
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            subscriber = feed.subscribe() if replay is None else None
            try:
                if replay is not None:
                    self.write_event({"type": "reader_reset"})
                    if roster:
                        self.write_event(roster)
                    start = time.monotonic()
                    for event in replay:
                        time.sleep(max(0, start + event["time"] / args.speed - time.monotonic()))
                        self.write_event(event)
                while True:
                    event = None
                    try:
                        if subscriber is None:
                            time.sleep(10)
                        else:
                            event = subscriber.get(timeout=10)
                            if event is None:
                                return
                    except queue.Empty:
                        pass
                    if event is None:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                    else:
                        self.write_event(event)
                        if event.get("type") == "reader_reset" and feed.roster:
                            self.write_event(feed.roster)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                if subscriber is not None:
                    feed.unsubscribe(subscriber)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    if replay is None:
        def run_live():
            feed.read_stdin()
            if args.stop_on_eof:
                server.shutdown()

        threading.Thread(target=run_live, daemon=True).start()
    try:
        print(f"Observer relay listening at http://127.0.0.1:{args.port}/events", file=sys.stderr)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

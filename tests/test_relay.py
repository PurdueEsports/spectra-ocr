import copy
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

from tests import FIXTURES, REPO
from tests.support import EventStream, free_port, wait_for_port

from reader_relay import LiveFeed, load_replay, load_roster, make_handler

EXAMPLE_ROSTER = REPO / "examples/roster.json"


def write_roster(data):
    folder = tempfile.TemporaryDirectory()
    path = Path(folder.name) / "roster.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return folder, path


class RosterTests(unittest.TestCase):
    def setUp(self):
        self.roster = json.loads(EXAMPLE_ROSTER.read_text(encoding="utf-8"))

    def check_rejected(self, change):
        data = copy.deepcopy(self.roster)
        change(data)
        folder, path = write_roster(data)
        with folder, self.assertRaises(ValueError):
            load_roster(path)

    def test_example_roster_is_valid(self):
        message = load_roster(EXAMPLE_ROSTER)
        self.assertEqual(message["type"], "roster")
        self.assertEqual([len(team["players"]) for team in message["roster"]["teams"]], [5, 5])

    def test_no_roster(self):
        self.assertIsNone(load_roster(None))

    def test_rejects_four_players(self):
        self.check_rejected(lambda data: data["teams"][0]["players"].pop())

    def test_rejects_duplicate_ids(self):
        def duplicate(data):
            data["teams"][1]["players"][0]["id"] = data["teams"][0]["players"][0]["id"]
        self.check_rejected(duplicate)

    def test_rejects_two_starting_attackers(self):
        def both(data):
            for team in data["teams"]:
                team["startsAttacking"] = True
        self.check_rejected(both)

    def test_rejects_text_ids_and_bad_aliases(self):
        def text_id(data):
            data["teams"][0]["players"][0]["id"] = "1"
        def aliases(data):
            data["teams"][0]["players"][0]["aliases"] = "Player"
        self.check_rejected(text_id)
        self.check_rejected(aliases)


class LiveFeedTests(unittest.TestCase):
    def drain(self, subscriber):
        events = []
        while not subscriber.empty():
            events.append(subscriber.get_nowait())
        return events

    def test_new_subscriber_gets_reset_then_cached_state_in_order(self):
        feed = LiveFeed()
        feed.publish({"type": "round_won", "score": [1, 0]})
        feed.publish({"type": "kill_feed_candidate"})
        feed.publish({"type": "hud_score", "score": [1, 0]})
        events = self.drain(feed.subscribe())
        self.assertEqual([event["type"] for event in events], ["reader_reset", "round_won", "hud_score"])

    def test_reset_clears_state_but_keeps_current_map(self):
        feed = LiveFeed()
        feed.publish({"type": "current_map", "map": "Ascent"})
        feed.publish({"type": "hud_score", "score": [5, 3]})
        feed.publish({"type": "reader_reset"})
        events = self.drain(feed.subscribe())
        self.assertEqual(events, [{"type": "reader_reset"}, {"type": "current_map", "map": "Ascent"}])

    def test_roster_message_replaces_roster(self):
        feed = LiveFeed({"type": "roster", "roster": "old"})
        feed.publish({"type": "roster", "roster": "new"})
        self.assertEqual(feed.roster["roster"], "new")

    def test_full_subscriber_is_dropped(self):
        feed = LiveFeed()
        subscriber = feed.subscribe()
        for _ in range(200):
            feed.publish({"type": "kill_feed_candidate"})
        self.assertNotIn(subscriber, feed.subscribers)
        self.assertEqual(self.drain(subscriber), [None])


class StreamTests(unittest.TestCase):
    def serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port

    def test_live_stream_sends_roster_after_each_reset(self):
        roster = load_roster(EXAMPLE_ROSTER)
        feed = LiveFeed(roster)
        port = self.serve(make_handler(feed))
        with EventStream(port) as stream:
            self.assertEqual(stream.take(2), [{"type": "reader_reset"}, roster])
            feed.publish({"type": "round_won", "score": [1, 0], "time": 3.5})
            self.assertEqual(stream.next()["time"], 3.5)
            feed.publish({"type": "reader_reset"})
            self.assertEqual(stream.take(2), [{"type": "reader_reset"}, roster])

    def test_other_paths_are_not_found(self):
        from http.client import HTTPConnection
        port = self.serve(make_handler(LiveFeed()))
        connection = HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/")
        self.assertEqual(connection.getresponse().status, 404)
        connection.close()

    def test_replay_file_requires_clip_for_combined_files(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "combined.jsonl"
            path.write_text('{"clip": "a", "time": 1, "type": "x"}\n{"clip": "b", "time": 0, "type": "y"}\n',
                            encoding="utf-8")
            with self.assertRaises(ValueError):
                load_replay(path)
            self.assertEqual([row["type"] for row in load_replay(path, "b")], ["y"])


class RelayCommandTests(unittest.TestCase):
    def start(self, *arguments, **options):
        port = free_port()
        process = subprocess.Popen([sys.executable, str(REPO / "reader/reader_relay.py"), "--port", str(port),
                                    *map(str, arguments)], stderr=subprocess.DEVNULL, **options)

        def stop():
            process.kill()
            process.wait(5)
            if process.stdin:
                process.stdin.close()

        self.addCleanup(stop)
        wait_for_port(port)
        return process, port

    def test_replay_streams_fixture_in_capture_order(self):
        _, port = self.start("--replay", FIXTURES / "events.jsonl", "--speed", "40", "--roster", EXAMPLE_ROSTER)
        expected = [json.loads(line) for line in (FIXTURES / "events.jsonl").read_text(encoding="utf-8").splitlines()]
        with EventStream(port) as stream:
            self.assertEqual([event["type"] for event in stream.take(2)], ["reader_reset", "roster"])
            self.assertEqual(stream.take(len(expected)), expected)

    def test_live_mode_relays_stdin(self):
        process, port = self.start(stdin=subprocess.PIPE)
        with EventStream(port) as stream:
            self.assertEqual(stream.next(), {"type": "reader_reset"})
            process.stdin.write(b'{"type": "round_won", "score": [1, 0], "time": 2.0}\nnot json\n')
            process.stdin.flush()
            self.assertEqual(stream.next()["score"], [1, 0])
            process.stdin.close()
            self.assertEqual(stream.next(), {"type": "reader_reset"})


if __name__ == "__main__":
    unittest.main()

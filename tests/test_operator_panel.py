import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from tests import REPO
from tests.support import free_port

try:
    import cv2  # noqa: F401
except ImportError:  # The panel needs the reader's dependencies.
    operator_panel = None
else:
    import operator_panel


def drain(subscriber):
    events = []
    while not subscriber.empty():
        events.append(subscriber.get_nowait())
    return events


@unittest.skipIf(operator_panel is None, "OpenCV isn't installed; run with the .venv interpreter")
class OperatorTests(unittest.TestCase):
    def make_panel(self, settings=None, current_map=None):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        workspace = Path(folder.name)
        saved = {"relay_port": free_port(), "overlay_port": free_port(), **(settings or {})}
        (workspace / "settings.json").write_text(json.dumps(saved), encoding="utf-8")
        if current_map is not None:
            (workspace / "current-map.json").write_text(json.dumps(current_map), encoding="utf-8")
        panel = operator_panel.Operator(workspace)
        self.addCleanup(panel.close)
        return panel

    def test_settings_from_older_versions_are_filtered(self):
        panel = self.make_panel({"retired_setting": 1, "fps": 30})
        self.assertEqual(panel.config.keys(), operator_panel.DEFAULTS.keys())
        self.assertEqual(panel.config["fps"], 30)

    def test_default_paths_are_repository_relative(self):
        for key in ("roster", "assets", "spike_template", "layout", "frontend_dist"):
            with self.subTest(key=key):
                value = operator_panel.DEFAULTS[key]
                self.assertFalse(Path(value).is_absolute())
                self.assertNotIn("\\", value)
        self.assertTrue((REPO / operator_panel.DEFAULTS["spike_template"]).is_file())

    def test_saved_current_map_reaches_new_subscribers(self):
        panel = self.make_panel(current_map="Lotus")
        events = drain(panel.session.feed.subscribe())
        self.assertIn({"type": "current_map", "map": "Lotus"}, events)

    def test_save_settings_validates_server_addresses(self):
        panel = self.make_panel()
        for change in ({"overlay_port": panel.config["relay_port"]}, {"overlay_port": 70000},
                       {"lan_ip": "reader-pc"}, {"lan_ip": "fe80::1"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                panel.save_settings({**panel.config, **change})
        with self.assertRaises(ValueError):
            panel.save_settings({key: value for key, value in panel.config.items() if key != "lan_ip"})

    def test_save_settings_moves_the_overlay_server(self):
        panel = self.make_panel()
        panel.apply_servers()
        port = free_port()
        saved = panel.save_settings({**panel.config, "overlay_port": port, "lan_ip": " 127.0.0.1 "})
        self.assertEqual(saved["lan_ip"], "127.0.0.1")
        status = panel.status()
        self.assertEqual(status["overlay"]["url"], f"http://127.0.0.1:{port}")
        self.assertIsNone(status["relay_error"])
        written = json.loads((panel.workspace / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(written["overlay_port"], port)

    def test_status_includes_vmix_links(self):
        panel = self.make_panel({"postgame_group_code": "GROUP 1"})
        panel.apply_servers()
        overlay = panel.status()["overlay"]
        self.assertTrue(overlay["match"].endswith("/overlay?groupCode=GROUP%201&reader=%2Fevents"))
        self.assertTrue(overlay["postgame"].endswith("/postgame"))

    def test_relay_port_clash_does_not_stop_the_overlay(self):
        from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
        blocker = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
        self.addCleanup(blocker.server_close)
        panel = self.make_panel({"relay_port": blocker.server_port})
        panel.apply_servers()
        status = panel.status()
        self.assertIn(str(blocker.server_port), status["relay_error"])
        self.assertTrue(status["overlay"]["running"])


@unittest.skipIf(operator_panel is None, "OpenCV isn't installed; run with the .venv interpreter")
class ForwardTests(unittest.TestCase):
    def forward(self, lines):
        session = operator_panel.ReaderSession()
        subscriber = session.feed.subscribe()
        reader = SimpleNamespace(stdout=io.BytesIO(b"".join(line + b"\n" for line in lines)), poll=lambda: 0)
        session.forward(reader, None)
        return session, drain(subscriber)[1:]

    def test_reader_events_reach_the_feed_unchanged(self):
        events = [{"type": "kill_feed_candidate", "time": 4.25, "victim": {"slot": "left_1"}},
                  {"type": "round_won", "time": 9.5, "score": [1, 0]}]
        session, published = self.forward([json.dumps(event).encode() for event in events])
        self.assertEqual(published, events)
        self.assertEqual(session.last_score, [1, 0])
        self.assertEqual(session.counts["round_won"], 1)

    def test_invalid_lines_are_skipped_and_logged(self):
        session, published = self.forward([b"not json", b"[1, 2]", b'{"no_type": true}',
                                           b'{"type": "hud_score", "score": [2, 1], "time": 1}'])
        self.assertEqual([event["type"] for event in published], ["hud_score"])
        self.assertEqual(sum("skipped invalid JSON" in line for line in session.logs), 3)

    def test_score_never_moves_backwards(self):
        session, _ = self.forward([b'{"type": "hud_score", "score": [5, 3], "time": 1}',
                                   b'{"type": "hud_score", "score": [4, 3], "time": 2}'])
        self.assertEqual(session.last_score, [5, 3])


if __name__ == "__main__":
    unittest.main()

from http.client import HTTPConnection
from pathlib import Path
import tempfile
import unittest
from urllib.parse import quote

from tests.support import EventStream, free_port

from overlay_server import OverlayServer, bind_address
import project
from reader_relay import LiveFeed


class BindAddressTests(unittest.TestCase):
    def test_blank_means_every_interface(self):
        self.assertEqual(bind_address(""), "0.0.0.0")
        self.assertEqual(bind_address("  "), "0.0.0.0")
        self.assertEqual(bind_address(None), "0.0.0.0")

    def test_accepts_ipv4_only(self):
        self.assertEqual(bind_address(" 192.168.1.50 "), "192.168.1.50")
        for value in ("reader-pc", "192.168.1", "::1", "192.168.1.50:8080"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                bind_address(value)


class OverlayServerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.dist = root / "dist/browser"
        (self.dist / "assets").mkdir(parents=True)
        (self.dist / "index.html").write_text("<app-root></app-root>", encoding="utf-8")
        (self.dist / "main-ABC.js").write_text("console.log('overlay');", encoding="utf-8")
        (self.dist / "assets/clip.webm").write_bytes(bytes(range(100)))
        (root / "secret.txt").write_text("outside the build", encoding="utf-8")
        self.postgame_dir = root / "postgame"
        self.postgame_dir.mkdir()
        page = root / "postgame.html"
        page.write_text("<img>", encoding="utf-8")
        self.feed = LiveFeed({"type": "roster", "roster": {"teams": []}})
        self.server = OverlayServer(self.feed, page, self.postgame_dir)
        self.server.apply("", 0, self.dist)
        self.addCleanup(self.server.stop)
        self.port = self.server.server.server_port

    def request(self, path, method="GET", headers=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response, body

    def test_status_reports_a_reachable_url(self):
        status = self.server.status()
        self.assertTrue(status["running"])
        self.assertEqual(self.server.server.server_address[0], "0.0.0.0")
        self.assertEqual(status["url"], f"http://{project.lan_address()}:{self.port}")
        self.server.apply("127.0.0.1", 0, self.dist)
        self.assertEqual(self.server.status()["url"], f"http://127.0.0.1:{self.server.server.server_port}")

    def test_routes_fall_back_to_the_angular_app(self):
        for path in ("/", "/overlay?groupCode=ABC&reader=%2Fevents", "/mapban/xyz", "/missing.js"):
            with self.subTest(path=path):
                response, body = self.request(path)
                self.assertEqual(response.status, 200)
                self.assertEqual(body, b"<app-root></app-root>")
                self.assertEqual(response.getheader("Content-Type"), "text/html; charset=utf-8")

    def test_scripts_use_a_javascript_type(self):
        response, body = self.request("/main-ABC.js")
        self.assertEqual(response.getheader("Content-Type"), "text/javascript; charset=utf-8")
        self.assertEqual(body, b"console.log('overlay');")

    def test_paths_cannot_leave_the_build(self):
        secret = quote((self.dist.parent.parent / "secret.txt").as_posix())
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt", "/..%2fsecret.txt",
                     "/..%5csecret.txt", "/assets%5c..%5c..%5csecret.txt", "/" + secret.lstrip("/")):
            with self.subTest(path=path):
                _, body = self.request(path)
                self.assertNotIn(b"outside the build", body)

    def test_head_sends_headers_only(self):
        response, body = self.request("/main-ABC.js", "HEAD")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Length"), str(len("console.log('overlay');")))
        self.assertEqual(body, b"")

    def test_etag_revalidation(self):
        response, _ = self.request("/main-ABC.js")
        self.assertEqual(response.getheader("Cache-Control"), "no-cache")
        etag = response.getheader("ETag")
        response, body = self.request("/main-ABC.js", headers={"If-None-Match": etag})
        self.assertEqual(response.status, 304)
        self.assertEqual(body, b"")

    def test_byte_ranges(self):
        response, body = self.request("/assets/clip.webm", headers={"Range": "bytes=10-19"})
        self.assertEqual(response.status, 206)
        self.assertEqual(body, bytes(range(10, 20)))
        self.assertEqual(response.getheader("Content-Range"), "bytes 10-19/100")
        response, body = self.request("/assets/clip.webm", headers={"Range": "bytes=-5"})
        self.assertEqual(body, bytes(range(95, 100)))
        response, _ = self.request("/assets/clip.webm", headers={"Range": "bytes=200-"})
        self.assertEqual(response.status, 416)

    def test_postgame_page_and_latest_image(self):
        for path in ("/postgame", "/postgame/"):
            response, body = self.request(path)
            self.assertEqual((response.status, body), (200, b"<img>"))
        response, _ = self.request("/postgame/latest.png", "HEAD")
        self.assertEqual(response.status, 404)
        (self.postgame_dir / "latest.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        response, body = self.request("/postgame/latest.png")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "image/png")
        self.assertTrue(response.getheader("Last-Modified"))

    def test_events_share_the_relay_feed(self):
        with EventStream(self.port) as stream:
            self.assertEqual([event["type"] for event in stream.take(2)], ["reader_reset", "roster"])
            self.feed.publish({"type": "spike_planted", "time": 12.25})
            self.assertEqual(stream.next(), {"type": "spike_planted", "time": 12.25})

    def test_missing_build_explains_setup(self):
        (self.dist / "index.html").unlink()
        response, body = self.request("/overlay")
        self.assertEqual(response.status, 404)
        self.assertIn(b"spectra.py setup", body)

    def test_apply_restarts_only_when_settings_change(self):
        server = self.server.server
        self.server.apply("", 0, self.dist)
        self.assertIs(self.server.server, server)
        self.server.apply("", free_port(), self.dist)
        self.assertIsNot(self.server.server, server)

    def test_port_in_use_is_reported(self):
        other = OverlayServer(self.feed, Path("unused"), self.postgame_dir)
        other.apply("127.0.0.1", self.port, self.dist)
        status = other.status()
        self.assertFalse(status["running"])
        self.assertIn(str(self.port), status["error"])


if __name__ == "__main__":
    unittest.main()

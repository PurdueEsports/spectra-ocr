"""Serve the built VAL26 overlay, reader events and post-game graphic to vMix.

This replaces the Caddy proxy for the usual single-PC setup. It answers on one
address and port: the built Angular app with a fallback to ``index.html``,
``/events`` from the in-process relay feed, and the post-game page and image.
"""
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler
import ipaddress
import mimetypes
from pathlib import Path
import re
from threading import Thread
from urllib.parse import unquote, urlsplit

from reader_relay import ExclusiveServer, send_stream_headers, stream_live


# Fixed types: on Windows, mimetypes reads the registry, which can map .js to
# text/plain and break the overlay's module scripts.
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
}
RANGE = re.compile(r"bytes=(\d*)-(\d*)$")


def content_type(path):
    suffix = path.suffix.lower()
    return CONTENT_TYPES.get(suffix) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def bind_address(value):
    """Return the IPv4 address to bind: blank means loopback only."""
    value = (value or "").strip()
    if not value:
        return "127.0.0.1"
    return str(ipaddress.IPv4Address(value))


def make_handler(feed, frontend_dist, postgame_page, postgame_dir):
    frontend_dist = Path(frontend_dist).resolve()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def resolve(self, path):
            """Map a request path to a file, as Caddy's try_files {path} /index.html did."""
            if path == "/events":
                return "events"
            if path in ("/postgame", "/postgame/"):
                return postgame_page
            if path == "/postgame/latest.png":
                return postgame_dir / "latest.png"
            try:
                candidate = frontend_dist / unquote(path).lstrip("/")
                # Check before resolving: on Windows, a request for a drive or
                # \\host\share path would otherwise make resolve() touch it.
                if candidate.is_relative_to(frontend_dist):
                    candidate = candidate.resolve()
                    if candidate.is_relative_to(frontend_dist) and candidate.is_file():
                        return candidate
            except (OSError, ValueError):
                pass
            return frontend_dist / "index.html"

        def do_GET(self):
            self.respond(head=False)

        def do_HEAD(self):
            self.respond(head=True)

        def respond(self, head):
            target = self.resolve(urlsplit(self.path).path)
            if target == "events":
                if head:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.close_connection = True
                send_stream_headers(self)
                stream_live(self.wfile, feed)
                return
            if not target.is_file():
                message = (b"Build the VAL26 overlay with `python spectra.py setup`."
                           if target.name == "index.html" else b"Not found")
                self.plain(404, message, head)
                return
            stat = target.stat()
            etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            start, end = 0, stat.st_size - 1
            status = 200
            requested = RANGE.match(self.headers.get("Range", ""))
            if requested and any(requested.groups()) and stat.st_size:
                first, last = requested.groups()
                if first:
                    start, end = int(first), min(int(last), end) if last else end
                elif last:
                    start = max(0, stat.st_size - int(last))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{stat.st_size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", content_type(target))
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{stat.st_size}")
            self.send_header("ETag", etag)
            self.send_header("Last-Modified", formatdate(stat.st_mtime, usegmt=True))
            # Revalidate every time, so a rebuilt overlay or new graphic shows on refresh.
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if head:
                return
            with target.open("rb") as source:
                source.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = source.read(min(1 << 16, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def plain(self, status, body, head=False):
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def log_message(self, *_args):
            pass

    return Handler


class OverlayServer:
    """The vMix-facing server, restarted when its address settings change."""

    def __init__(self, feed, postgame_page, postgame_dir):
        self.feed = feed
        self.postgame_page = Path(postgame_page)
        self.postgame_dir = Path(postgame_dir)
        self.server = None
        self.settings = None
        self.error = None

    def apply(self, host, port, frontend_dist):
        settings = (bind_address(host), port, str(Path(frontend_dist).resolve()))
        if self.server is not None and settings == self.settings:
            return
        self.stop()
        self.settings = settings
        try:
            handler = make_handler(self.feed, settings[2], self.postgame_page, self.postgame_dir)
            self.server = ExclusiveServer(settings[:2], handler)
        except OSError as error:
            self.server = None
            self.error = (f"Could not listen on {settings[0]}:{port}: {error.strerror or error}. "
                          "Check the LAN IP and that Caddy or another program isn't using the port.")
            return
        self.error = None
        Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        server, self.server = self.server, None
        if server is not None:
            server.shutdown()
            server.server_close()

    def status(self):
        if self.server is None:
            return {"running": False, "error": self.error, "url": None}
        host, port = self.server.server_address[:2]
        return {"running": True, "error": None, "url": f"http://{host}:{port}"}

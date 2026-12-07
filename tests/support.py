"""Shared helpers: free ports and a small Server-Sent Events reader."""
from http.client import HTTPConnection
import json
import socket
import time


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_for_port(port, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(f"Nothing listening on {port}")


class EventStream:
    """Read `data:` messages from an /events stream."""

    def __init__(self, port, path="/events", timeout=5):
        self.connection = HTTPConnection("127.0.0.1", port, timeout=timeout)
        self.connection.request("GET", path)
        self.response = self.connection.getresponse()

    def next(self):
        while True:
            line = self.response.readline()
            if not line:
                raise EOFError("Stream closed")
            if line.startswith(b"data: "):
                return json.loads(line[6:])

    def take(self, count):
        return [self.next() for _ in range(count)]

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

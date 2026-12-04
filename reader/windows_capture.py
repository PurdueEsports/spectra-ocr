"""Windows display capture via the Desktop Duplication API."""
import sys
import time


def dxcam_module():
    if sys.platform != "win32":
        raise RuntimeError("Desktop capture requires a Windows desktop session")
    try:
        import dxcam
    except ImportError as error:
        raise RuntimeError("Install the Windows reader dependencies from requirements.txt") from error
    return dxcam


class DesktopCapture:
    def __init__(self, adapter, display, fps):
        self.camera = dxcam_module().create(device_idx=adapter, output_idx=display, output_color="BGR")
        self.interval = 1 / fps
        self.next_poll = 0.0

    def read(self):
        # Poll for a fresh desktop presentation at the requested cadence.
        # Grab returns an owned frame so the scoreboard worker can retain it.
        deadline = time.monotonic() + 5
        while True:
            delay = self.next_poll - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self.next_poll = time.monotonic() + self.interval
            frame = self.camera.grab()
            if frame is not None:
                return True, frame
            if time.monotonic() >= deadline:
                raise RuntimeError("Desktop capture stalled. Check the selected display and keep the session unlocked.")

    def release(self):
        self.camera.release()

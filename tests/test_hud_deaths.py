import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reader"))

from live_broadcast_reader import HudDeathDetector, HudHealthBars  # noqa: E402

CENTERS = [x for side in HudHealthBars.CENTERS for x in side]
RED, TEAL = (110, 105, 165), (145, 150, 125)


def hud(dead=(), size=(1920, 1080), background=None):
    """A frame whose top-bar portraits are detailed, or flat tinted silhouettes for dead slots."""
    rng = np.random.default_rng(7)
    frame = np.full((1080, 1920, 3), 60, np.uint8)
    for slot, x in enumerate(CENTERS):
        region = frame[26:70, x - 22:x + 22]
        if background is not None:
            region[:] = background
        elif slot in dead:
            region[:] = RED if slot < 5 else TEAL
            region[18:26, 18:26] = 130  # a faint outline
        else:
            region[:] = rng.integers(0, 256, region.shape, np.uint8)
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


class HudDeathTests(unittest.TestCase):
    def scan(self, detector, frame, start, count=4):
        events = [detector.scan(frame, start + i * .2) for i in range(count)]
        return [event for event in events if event]

    def test_reports_deaths_then_the_next_round(self):
        detector = HudDeathDetector()
        events = self.scan(detector, hud(dead=(1, 3, 7, 8), size=(2560, 1440)), 0)
        self.assertEqual(events, [{"type": "hud_alive",
                                   "left": [True, False, True, False, True],
                                   "right": [True, True, False, False, True]}])
        self.assertEqual(self.scan(detector, hud(dead=(1, 3, 7, 8)), 1), [])
        events = self.scan(detector, hud(), 2)
        self.assertEqual(events[0]["left"] + events[0]["right"], [True] * 10)

    def test_needs_three_agreeing_reads(self):
        detector = HudDeathDetector()
        self.assertEqual(len(self.scan(detector, hud(), 0, count=3)), 1)
        self.assertEqual(self.scan(detector, hud(dead=(2,)), 1, count=2), [])
        self.assertEqual(self.scan(detector, hud(), 2, count=1), [])
        self.assertEqual(self.scan(detector, hud(dead=(2,)), 3, count=2), [])
        self.assertEqual(len(self.scan(detector, hud(dead=(2,)), 4, count=1)), 1)

    def test_flat_frames_stay_unknown(self):
        detector = HudDeathDetector()
        self.assertEqual(self.scan(detector, hud(background=0), 0), [])
        self.assertEqual(self.scan(detector, hud(background=255), 1), [])
        # Every portrait flat and tinted can't happen in play.
        self.assertEqual(self.scan(detector, hud(dead=range(10)), 2), [])


if __name__ == "__main__":
    unittest.main()

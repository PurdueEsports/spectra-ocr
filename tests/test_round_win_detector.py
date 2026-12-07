import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reader"))

from live_broadcast_reader import RoundWinDetector  # noqa: E402


class ScriptedOcr:
    """Returns the scripted (left, right) score; None reads as unreadable."""

    def __init__(self):
        self.score = None

    def read(self, side, crop, field):
        if self.score is None:
            return {"value": None, "review": True}
        return {"value": self.score[0 if side == "left" else 1], "review": False}


class RoundWinDetectorTests(unittest.TestCase):
    FRAME = np.zeros((1080, 1920, 3), np.uint8)

    def setUp(self):
        self.ocr = ScriptedOcr()
        self.detector = RoundWinDetector(self.ocr)
        self.time = 0.0
        self.events = []

    def show(self, score, seconds):
        self.ocr.score = score
        end = self.time + seconds
        while self.time < end - 1e-9:
            event = self.detector.scan(self.FRAME, self.time)
            if event:
                self.events.append(event)
            self.time += .05

    def test_brief_misread_jump_is_ignored_and_real_win_follows(self):
        self.show((4, 3), 1)
        self.show((9, 3), .5)
        self.show(None, .1)
        self.show((5, 3), 1)
        self.assertEqual([e["type"] for e in self.events], ["hud_score", "round_won"])
        self.assertEqual(self.events[1]["previous_score"], [4, 3])
        self.assertEqual(self.events[1]["score"], [5, 3])

    def test_unreadable_frames_do_not_restart_the_jump_hold(self):
        self.show((4, 3), 1)
        self.show((9, 3), 1)
        self.show(None, .2)
        self.show((9, 3), 1.2)
        self.assertEqual(self.events[-1], {"type": "hud_score", "score": [9, 3]})

    def test_held_jump_and_drop_resync(self):
        self.show((4, 3), 1)
        self.show((10, 8), 1.9)
        self.assertEqual(len(self.events), 1)
        self.show((10, 8), .3)
        self.assertEqual(self.events[-1], {"type": "hud_score", "score": [10, 8]})
        self.show((0, 0), 2.5)
        self.assertEqual(self.events[-1], {"type": "hud_score", "score": [0, 0]})

    def test_one_point_win_is_immediate(self):
        self.show((4, 3), 1)
        self.show((4, 4), .2)
        self.assertEqual(self.events[-1]["type"], "round_won")
        self.assertEqual(self.events[-1]["winner_display_side"], "right")


if __name__ == "__main__":
    unittest.main()

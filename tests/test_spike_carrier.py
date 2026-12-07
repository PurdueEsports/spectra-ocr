import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reader"))

from extract_broadcast_frame import carrier_icon, spike_mask  # noqa: E402
from live_broadcast_reader import HudHealthBars, SpikeCarrierDetector  # noqa: E402

CENTERS = [x for side in HudHealthBars.CENTERS for x in side]


def frame_with_icons(*slots, size=(1920, 1080), background=60):
    """A 1080p frame with the white carrier icon below the given top-bar slots, scaled to size."""
    frame = np.full((1080, 1920, 3), background, np.uint8)
    icon = cv2.resize(spike_mask(), (36, 35), interpolation=cv2.INTER_AREA) > .5
    for slot in slots:
        x = CENTERS[slot] - 18
        frame[93:128, x:x + 36][icon] = 255
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


class SpikeCarrierTests(unittest.TestCase):
    def scan(self, detector, frame, start, count=4):
        events = [detector.scan(frame, start + i * .2) for i in range(count)]
        return [event for event in events if event]

    def test_reports_the_slot_then_its_disappearance(self):
        detector = SpikeCarrierDetector(spike_mask())
        events = self.scan(detector, frame_with_icons(6, size=(2560, 1440)), 0)
        self.assertEqual(len(events), 1)
        self.assertEqual((events[0]["display_side"], events[0]["slot"]), ("right", 2))
        self.assertEqual(self.scan(detector, frame_with_icons(6), 1), [])
        events = self.scan(detector, frame_with_icons(), 2)
        self.assertEqual(events, [{"type": "spike_carrier", "display_side": None, "slot": None}])

    def test_needs_three_agreeing_reads(self):
        detector = SpikeCarrierDetector(spike_mask())
        self.assertEqual(self.scan(detector, frame_with_icons(1), 0, count=2), [])
        self.assertEqual(self.scan(detector, frame_with_icons(3), 1, count=2), [])
        self.assertEqual(len(self.scan(detector, frame_with_icons(3), 2, count=1)), 1)

    def test_two_icons_or_bright_scenery_stay_unknown(self):
        detector = SpikeCarrierDetector(spike_mask())
        self.assertEqual(self.scan(detector, frame_with_icons(1, 7), 0), [])
        self.assertEqual(self.scan(detector, frame_with_icons(background=240), 1), [])

    def test_carrier_icon_is_tristate(self):
        icon = cv2.resize(spike_mask(), (40, 39)) > .5
        mask = np.zeros((52, 58), bool)
        mask[6:45, 9:49] = icon
        self.assertIs(carrier_icon(mask, range(36, 46, 2))["value"], True)
        self.assertIs(carrier_icon(np.zeros((52, 58), bool), range(36, 46, 2))["value"], False)
        self.assertIsNone(carrier_icon(np.ones((52, 58), bool), range(36, 46, 2))["value"])


if __name__ == "__main__":
    unittest.main()

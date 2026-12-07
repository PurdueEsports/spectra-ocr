import unittest

import numpy as np

from live_broadcast_reader import HudHealthBars


def band_with_bar(width, x=667, track=0, color=(250, 250, 250)):
    """A normalized 1920x22 HUD band (y 72-94) with a bar at the slot's left edge.

    `color` is BGR for the remaining HP; `track` adds that many px of the grey
    lost-HP track after it, as the observer HUD draws.
    """
    band = np.full((22, 1920, 3), 40, np.uint8)
    left = x - 20
    band[4:10, left:left + width] = color
    band[4:10, left + width:left + width + track] = 209
    return band


class HealthBarTests(unittest.TestCase):
    def test_full_bars_read_full_across_measured_widths(self):
        # Full-HP frames measured 35-38 px per white fill.
        for width in (35, 36, 38, 41):
            self.assertEqual(HudHealthBars.fill(band_with_bar(width), 667), 1.0, width)

    def test_partial_bars_scale_to_tenths(self):
        self.assertEqual(HudHealthBars.fill(band_with_bar(18), 667), 0.5)
        self.assertEqual(HudHealthBars.fill(band_with_bar(4), 667), 0.1)

    def test_grey_track_is_lost_hp(self):
        # The grey track after the fill once made every damaged bar read full.
        self.assertEqual(HudHealthBars.fill(band_with_bar(23, track=16), 667), 0.6)
        self.assertEqual(HudHealthBars.fill(band_with_bar(37, track=2), 667), 1.0)

    def test_low_hp_red_fill_with_track(self):
        # Measured on a 1080p capture: 13 px of red, 39 px of bar in total.
        red = (86, 92, 240)
        self.assertEqual(HudHealthBars.fill(band_with_bar(13, track=26, color=red), 667), 0.3)
        self.assertEqual(HudHealthBars.fill(band_with_bar(16, track=23, color=red), 667), 0.4)

    def test_track_alone_is_unknown(self):
        self.assertIsNone(HudHealthBars.fill(band_with_bar(0, track=38), 667))

    def test_missing_bar_is_unknown(self):
        self.assertIsNone(HudHealthBars.fill(band_with_bar(0), 667))


if __name__ == "__main__":
    unittest.main()

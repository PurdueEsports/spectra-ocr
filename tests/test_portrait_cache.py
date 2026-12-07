import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reader"))

from agent_select import PortraitCache, PortraitMatcher  # noqa: E402


class FakeMatcher:
    """Scores 0.85 for the agent painted in a solid crop's blue channel, 0.4 otherwise."""
    AGENTS = {100: "Thorne", 110: "Cashew", 200: "Gumshoe"}
    ranked = staticmethod(PortraitMatcher.ranked)

    def __init__(self):
        self.full = 0

    def scores(self, crop, agents=None, sizes=None):
        if agents is None:
            self.full += 1
        truth = self.AGENTS.get(int(round(crop[..., 0].mean())))
        return {agent: .85 if agent == truth else .4 for agent in (agents or self.AGENTS.values())}


def solid(blue):
    crop = np.zeros((30, 28, 3), np.uint8)
    crop[..., 0] = blue
    return crop


class PortraitCacheTests(unittest.TestCase):
    def test_each_portrait_is_matched_once(self):
        matcher = FakeMatcher()
        cache = PortraitCache(matcher)
        first = cache.identify([solid(100), solid(200)])
        second = cache.identify([solid(200), solid(100)])
        self.assertEqual([r["value"] for r in first], ["Thorne", "Gumshoe"])
        self.assertEqual([r["value"] for r in second], ["Gumshoe", "Thorne"])
        self.assertEqual((matcher.full, cache.matches), (2, 2))

    def test_a_close_thumbnail_of_another_agent_is_matched_again(self):
        matcher = FakeMatcher()
        cache = PortraitCache(matcher)
        cache.identify([solid(100)])
        # Within the thumbnail tolerance, but the remembered agent doesn't score.
        result = cache.identify([solid(110)])
        self.assertEqual(result[0]["value"], "Cashew")
        self.assertEqual(matcher.full, 2)

    def test_an_empty_crop_is_unknown(self):
        result = PortraitCache(FakeMatcher()).identify([np.zeros((0, 0, 3), np.uint8)])
        self.assertEqual(result, [{"value": None, "candidates": [], "review": True}])


if __name__ == "__main__":
    unittest.main()

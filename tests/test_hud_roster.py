import json
import unittest

from tests import REPO

try:
    import cv2  # noqa: F401
except ImportError:  # The reader modules need OpenCV.
    hud_roster = None
else:
    import hud_roster


def example_roster():
    return json.loads((REPO / "examples/roster.json").read_text(encoding="utf-8"))


def slot(agent):
    return {"agent": {"value": agent}}


@unittest.skipIf(hud_roster is None, "OpenCV isn't installed; run with the .venv interpreter")
class HudRosterTests(unittest.TestCase):
    def test_consensus_prefers_the_reading_most_others_agree_with(self):
        readings = ["hupp$466", "P|", "hupp5466", "mo", "hupp5466", "huppS466", "P|", "B"]
        self.assertEqual(hud_roster.consensus(readings), "hupp5466")
        self.assertIsNone(hud_roster.consensus(["P|", "B", "~T"]))

    def test_join_pairs_tab_rows_with_hud_slots_by_agent(self):
        slots = [slot(agent) for agent in ("Clay", "Sage", "Jett", "Omen", "Sova")]
        # Tab rows are sorted by score, not HUD order.
        rows = [{"scores": {agent: .9 if agent == own else .3 for agent in ("Clay", "Sage", "Jett", "Omen", "Sova")}}
                for own in ("Sova", "Clay", "Omen", "Jett", "Sage")]
        order, _ = hud_roster.join(slots, rows)
        self.assertEqual(order, (1, 4, 3, 2, 0))

    def test_build_roster_keeps_known_players_and_adds_new_names(self):
        roster = example_roster()
        roster["teams"][1]["name"] = "Second"
        roster["teams"][0]["players"][0]["aliases"] = ["P1 alias"]
        # The left HUD team is roster team 2 here.
        players = [{"name": f"Player {index}", "agent": "Clay"} for index in (6, 7, 8, 9, 10)]
        players += [{"name": "p1 ALIAS", "agent": "Sage"}, {"name": " Player 2 ", "agent": "Sage"},
                    {"name": "Player 3", "agent": "Sage"}, {"name": "Player 4", "agent": "Sage"},
                    {"name": "프란조스", "agent": "Omen"}]
        updated = hud_roster.build_roster(roster, [1, 0], players, left_starts_attacking=False)
        left, right = updated["teams"]
        self.assertEqual(left["name"], "Second")
        self.assertEqual([left["startsAttacking"], right["startsAttacking"]], [False, True])
        self.assertEqual([p["id"] for p in left["players"]], [6, 7, 8, 9, 10])
        self.assertEqual(right["players"][0], {"id": 1, "name": "Player 1", "agent": "Sage", "aliases": ["P1 alias"]})
        self.assertEqual(right["players"][4], {"id": 11, "name": "프란조스", "aliases": [], "agent": "Omen"})
        # The input roster is unchanged.
        self.assertEqual(roster["teams"][0]["players"][0]["agent"], "Deadeye")

    def test_build_roster_rejects_duplicates_and_blanks(self):
        players = [{"name": f"Player {index}", "agent": "Clay"} for index in range(1, 11)]
        players[9] = {"name": "Player 1", "agent": "Clay"}
        with self.assertRaisesRegex(ValueError, "more than one"):
            hud_roster.build_roster(example_roster(), [0, 1], players, True)
        players[9] = {"name": "  ", "agent": "Clay"}
        with self.assertRaisesRegex(ValueError, "right slot 5"):
            hud_roster.build_roster(example_roster(), [0, 1], players, True)


if __name__ == "__main__":
    unittest.main()

import json
import os
import shutil
import subprocess
import unittest

from tests import REPO

VAL26 = REPO / "vendor/Spectra-Frontend-VAL26"
TYPESCRIPT = VAL26 / "node_modules/typescript"


def find_node():
    for candidate in (
        REPO / ".venv/bin/node",
        REPO / ".venv/Scripts/node.exe",
        shutil.which("node"),
    ):
        if candidate and os.path.isfile(candidate):
            return str(candidate)
    return None


NODE = find_node()

HARNESS = r"""
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");
const ts = require(process.env.TS_PATH);

const val26 = process.env.VAL26_PATH;
let now = 0;
let nextTimerId = 1;
const timers = new Map();

globalThis.setTimeout = (fn, delay = 0) => {
  const id = nextTimerId++;
  timers.set(id, { at: now + delay, fn });
  return id;
};
globalThis.clearTimeout = (id) => timers.delete(id);
globalThis.requestAnimationFrame = (fn) => globalThis.setTimeout(fn, 0);

function advance(ms) {
  const target = now + ms;
  while (true) {
    let soonest = null;
    for (const [id, entry] of timers.entries()) {
      if (entry.at <= target && (!soonest || entry.at < soonest.entry.at)) {
        soonest = { id, entry };
      }
    }
    if (!soonest) break;
    timers.delete(soonest.id);
    now = soonest.entry.at;
    soonest.entry.fn();
  }
  now = target;
}

function loadTs(relPath, mocks = {}) {
  const fullPath = path.join(val26, relPath);
  const source = fs.readFileSync(fullPath, "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      experimentalDecorators: true,
    },
  });
  const mod = { exports: {} };
  const dir = path.dirname(fullPath);
  const req = (id) => {
    if (id in mocks) return mocks[id];
    const resolved = id.startsWith(".") ? path.resolve(dir, id) : id;
    if (resolved in mocks) return mocks[resolved];
    return require(resolved);
  };
  new Function("module", "exports", "require", outputText)(mod, mod.exports, req);
  return mod.exports;
}

const effects = [];
const angularCoreMock = {
  Component: () => (cls) => cls,
  Injectable: () => (cls) => cls,
  inject: (token) => token.__instance,
  signal: (initial) => {
    let value = initial;
    const fn = () => value;
    fn.set = (next) => {
      value = next;
    };
    return fn;
  },
  computed: (fn) => () => fn(),
  effect: (fn) => {
    effects.push(fn);
    return {};
  },
};

const { TranslateKeys } = loadTs("src/app/services/i18nHelper.ts");
const { ObserverReaderState } = loadTs("src/app/services/observer-reader.ts");

function makeBase(roster) {
  return {
    groupCode: "TEST",
    isRanked: false,
    isRunning: false,
    roundNumber: 0,
    roundPhase: "LOBBY",
    teams: roster.teams.map((t, i) => ({
      teamName: i === 0 ? "Alpha" : "Beta",
      teamUrl: "",
      teamTricode: i === 0 ? "ALP" : "BET",
      spentThisRound: 0,
      isAttacking: t.startsAttacking,
      roundsWon: 0,
      players: [],
    })),
    spikeState: { planted: false, detonated: false, defused: false },
    map: "Lotus",
    timeoutState: { techPause: false, leftTeam: false, rightTeam: false, timeRemaining: 0 },
    showAliveKDA: false,
    switchRound: 13,
    firstOtRound: 25,
    attackersWon: false,
    agentSelectStartTime: 0,
    toastInfo: {
      active: false,
      title: "",
      message: "",
      duration: null,
      eventLogoEnabled: false,
      selectedTeam: "none",
    },
    tools: {
      seriesInfo: { needed: 2, wonLeft: 0, wonRight: 0, mapInfo: [] },
      seedingInfo: { left: "", right: "" },
      tournamentInfo: { name: "Test", logoUrl: "", backdropUrl: "" },
      timeoutDuration: 60,
      timeoutCancellationGracePeriod: 10,
      timeoutCounter: { max: 2, left: 2, right: 2 },
      sponsorInfo: { enabled: false, duration: 5000, sponsors: [] },
      watermarkInfo: { spectraWatermark: true, customTextEnabled: false, customText: "" },
      playercamsInfo: {
        enable: false,
        removeTricodes: false,
        identifier: "",
        secret: "",
        endTime: 0,
        enabledPlayers: [],
        listenIn: false,
      },
      nameOverrides: { overrides: [] },
      roundWinBox: { type: "tournamentInfo", sponsors: [] },
      agentSelectActive: false,
    },
  };
}

function makeRoster(rightAgents = ["Deadeye", "Wraith", "Clay", "Thorne", "Sarge"]) {
  const leftNames = ["L1", "L2", "L3", "L4", "L5"];
  const rightNames = ["R1", "R2", "R3", "R4", "R5"];
  const leftAgents = ["Deadeye", "Wraith", "Clay", "Thorne", "Sarge"];
  return {
    teams: [
      {
        startsAttacking: false,
        players: leftNames.map((name, i) => ({ id: i + 1, name, agent: leftAgents[i], aliases: [] })),
      },
      {
        startsAttacking: true,
        players: rightNames.map((name, i) => ({ id: i + 6, name, agent: rightAgents[i], aliases: [] })),
      },
    ],
  };
}

function makeBoard(leftScores, rightScores, sideLeft = "defense", clock = "1:20") {
  const sideRight = sideLeft === "attack" ? "defense" : "attack";
  const leftNames = ["L1", "L2", "L3", "L4", "L5"];
  const rightNames = ["R1", "R2", "R3", "R4", "R5"];
  const rows = [
    ...leftNames.map((name, i) => ({
      side: sideLeft,
      name: { value: name, review: false },
      kills: { value: leftScores[i]?.k ?? 0, review: false },
      deaths: { value: leftScores[i]?.d ?? 0, review: false },
      assists: { value: 0, review: false },
      credits: { value: 1000, review: false },
      ultimate: { value: "1/7", review: false },
      weapon: { value: "Vandal", review: false },
      armor_icon: { value: "Heavy", review: false },
    })),
    ...rightNames.map((name, i) => ({
      side: sideRight,
      name: { value: name, review: false },
      kills: { value: rightScores[i]?.k ?? 0, review: false },
      deaths: { value: rightScores[i]?.d ?? 0, review: false },
      assists: { value: 0, review: false },
      credits: { value: 1000, review: false },
      ultimate: { value: "1/7", review: false },
      weapon: { value: "Vandal", review: false },
      armor_icon: { value: "Heavy", review: false },
    })),
  ];
  return {
    hud: {
      clock: { value: clock, review: false },
      hud_left_score: { value: 0, review: false },
      hud_right_score: { value: 0, review: false },
    },
    players: rows,
  };
}

function createHarness(roster) {
  timers.clear();
  effects.length = 0;
  now = 0;
  const base = makeBase(roster);
  const reader = new ObserverReaderState();
  let currentMatch = base;
  const dataModelStub = {
    observerReaderEnabled: () => true,
    match: () => currentMatch,
    teams: () => currentMatch.teams,
    roundWinBox: () => currentMatch.tools.roundWinBox,
    tournamentInfo: () => currentMatch.tools.tournamentInfo,
  };
  class DataModelService {}
  DataModelService.__instance = dataModelStub;
  const { EndroundBannerComponent } = loadTs(
    "src/app/components/combat/endround-banner/endround-banner.component.ts",
    {
      "@angular/core": angularCoreMock,
      "@ngx-translate/core": { TranslatePipe: class {} },
      [path.join(val26, "src/app/services/i18nHelper")]: { TranslateKeys },
      [path.join(val26, "src/app/services/dataModel.service")]: { DataModelService },
      [path.join(val26, "src/app/services/Types")]: {},
    },
  );
  const banner = new EndroundBannerComponent();
  const sync = () => {
    currentMatch = reader.merge(base);
    for (const fn of effects) fn();
  };
  const send = (event) => {
    if (reader.receive(event, base)) sync();
    return currentMatch;
  };
  send({ type: "reader_reset" });
  send({ type: "roster", roster });
  return { send, banner, match: () => currentMatch, advance, TranslateKeys };
}

const scenario = JSON.parse(fs.readFileSync(0, "utf8"));
const roster = makeRoster(scenario.rightAgents);
const h = createHarness(roster);
for (const step of scenario.steps) {
  if (step.board) {
    h.send({
      type: "scoreboard",
      time: step.time,
      data: makeBoard(step.board.left, step.board.right, step.board.sideLeft, step.board.clock),
    });
  } else if (step.advance !== undefined) {
    h.advance(step.advance);
  } else {
    h.send(step);
  }
}
const match = h.match();
console.log(JSON.stringify({
  roundWonType: h.banner.roundWonType(),
  roundPhase: match.roundPhase,
  roundNumber: match.roundNumber,
  clutch: h.banner.clutch,
  left: match.teams[0].players.map((p) => ({
    name: p.name,
    isAlive: p.isAlive,
    killsThisRound: p.killsThisRound,
    deathsThisRound: p.deathsThisRound,
    killedPlayerNames: p.killedPlayerNames,
  })),
  right: match.teams[1].players.map((p) => ({
    name: p.name,
    isAlive: p.isAlive,
    killsThisRound: p.killsThisRound,
    deathsThisRound: p.deathsThisRound,
    killedPlayerNames: p.killedPlayerNames,
  })),
}));
"""


def run_scenario(steps, right_agents=None):
    payload = {"steps": steps}
    if right_agents is not None:
        payload["rightAgents"] = right_agents
    env = dict(os.environ, TS_PATH=str(TYPESCRIPT), VAL26_PATH=str(VAL26))
    result = subprocess.run(
        [NODE, "-e", HARNESS],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(result.stdout)


def zeros():
    return [{"k": 0, "d": 0} for _ in range(5)]


@unittest.skipUnless(NODE and TYPESCRIPT.is_dir(), "Node and VAL26 TypeScript dependencies are required")
class CeremonyTests(unittest.TestCase):
    def test_ace_from_five_kill_feed_kills_with_tab_closed(self):
        steps = [
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
        ]
        for idx, victim in enumerate(("R1", "R2", "R3", "R4", "R5"), start=1):
            steps.append({
                "type": "kill_feed_candidate", "time": 5.0 + idx,
                "attacker": "L1", "victim": victim,
            })
        steps.extend([
            {"type": "round_won", "time": 11.0, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
        ])
        out = run_scenario(steps)
        self.assertEqual(out["roundWonType"], "endround.roundAce")
        self.assertEqual(out["left"][0]["killsThisRound"], 5)
        self.assertEqual(set(out["left"][0]["killedPlayerNames"]), {"R1", "R2", "R3", "R4", "R5"})

    def test_ace_from_scoreboard_plus_five_delta_without_revive(self):
        left = [{"k": 5, "d": 0}, *zeros()[1:]]
        right = [{"k": 0, "d": 1} for _ in range(5)]
        out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "hud_alive", "time": 8.0, "left": [True] * 5, "right": [False] * 5},
            {"type": "round_won", "time": 8.2, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"time": 8.5, "board": {"left": left, "right": right}},
            {"advance": 250},
        ])
        self.assertEqual(out["roundWonType"], "endround.roundAce")
        self.assertEqual(set(out["left"][0]["killedPlayerNames"]), {"R1", "R2", "R3", "R4", "R5"})

    def test_ace_with_four_resolved_and_one_unreadable_victim(self):
        steps = [
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 5.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L1", "victim": "R2"},
            {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L1", "victim": "R3"},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L1", "victim": "R4"},
            {"type": "kill_feed_candidate", "time": 9.0, "attacker": "L1", "victim": "EHUGA"},
            {"type": "hud_alive", "time": 9.4, "left": [True] * 5, "right": [False] * 5},
            {"type": "round_won", "time": 9.5, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
        ]
        out = run_scenario(steps)
        self.assertEqual(out["roundWonType"], "endround.roundAce")

    def test_no_false_ace_after_sage_revive_or_phoenix_ult(self):
        # Sage revives R1 so L1 gets 5 kills across only 4 distinct enemies.
        revive_out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 4.0, "attacker": "L1", "victim": "R1"},
            {"type": "hud_alive", "time": 4.2, "left": [True] * 5, "right": [False, True, True, True, True]},
            {"type": "hud_alive", "time": 5.0, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L1", "victim": "R2"},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L1", "victim": "R3"},
            {"type": "kill_feed_candidate", "time": 9.0, "attacker": "L1", "victim": "R4"},
            {"type": "kill_feed_candidate", "time": 10.0, "attacker": "L2", "victim": "R5"},
            {"type": "kill_feed_candidate", "time": 10.1, "attacker": "R5", "victim": "L5"},
            {"type": "round_won", "time": 10.2, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
        ])
        self.assertEqual(revive_out["roundWonType"], "endround.round_win")
        self.assertEqual(revive_out["left"][0]["killsThisRound"], 5)
        self.assertEqual(len(set(revive_out["left"][0]["killedPlayerNames"])), 4)

        # Phoenix ult + real Phoenix killed twice without hud_alive revive, plus unreadable 5th.
        phoenix_out = run_scenario(
            [
                {"type": "hud_score", "time": 0.1, "score": [0, 0]},
                {"type": "round_clock", "time": 0.2, "seconds": 25},
                {"type": "round_clock", "time": 1.0, "seconds": 99},
                {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
                {"type": "kill_feed_candidate", "time": 4.0, "attacker": "L1", "victim": "R1"},
                {"type": "kill_feed_candidate", "time": 5.0, "attacker": "L1", "victim": "R1"},
                {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L1", "victim": "R2"},
                {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L1", "victim": "R3"},
                {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L1", "victim": "EHUGA"},
                {"type": "kill_feed_candidate", "time": 9.0, "attacker": "L2", "victim": "R4"},
                {"type": "kill_feed_candidate", "time": 9.1, "attacker": "R4", "victim": "L5"},
                {"type": "hud_alive", "time": 9.4, "left": [True, True, True, True, False], "right": [False] * 5},
                {"type": "round_won", "time": 9.5, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
                {"advance": 250},
            ],
            right_agents=["Phoenix", "Wraith", "Clay", "Thorne", "Sarge"],
        )
        self.assertEqual(phoenix_out["roundWonType"], "endround.round_win")

    def test_clutch_requires_one_vs_two_plus_and_not_one_vs_one(self):
        clutch_out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "hud_alive", "time": 5.0, "left": [True, False, False, False, False], "right": [True, True, True, False, False]},
            {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L1", "victim": "R2"},
            {"type": "kill_feed_candidate", "time": 9.0, "attacker": "L1", "victim": "R3"},
            {"type": "round_won", "time": 9.1, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
        ])
        self.assertEqual(clutch_out["roundWonType"], "endround.roundClutch")

        one_v_one_out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            # Both teams drop to 1 alive simultaneously (never 1v2+).
            {"type": "hud_alive", "time": 5.0, "left": [True, False, False, False, False], "right": [True, False, False, False, False]},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L1", "victim": "R1"},
            {"type": "round_won", "time": 8.1, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
        ])
        self.assertEqual(one_v_one_out["roundWonType"], "endround.round_win")

    def test_team_ace_across_all_five_players(self):
        steps = [
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 4.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 5.0, "attacker": "L2", "victim": "R2"},
            {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L3", "victim": "R3"},
            {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L4", "victim": "R4"},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L5", "victim": "R5"},
            {"type": "round_won", "time": 8.1, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
        ]
        out = run_scenario(steps)
        self.assertEqual(out["roundWonType"], "endround.roundTeamAce")

    def test_flawless_updates_on_late_hud_alive_and_breaks_on_revive(self):
        # 5th enemy death confirmed by HudDeathDetector 0.5s after round_won (after initial 200ms banner reveal).
        flawless_out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 5.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L1", "victim": "R2"},
            {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L2", "victim": "R3"},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L3", "victim": "R4"},
            {"type": "round_won", "time": 9.0, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
            {"type": "hud_alive", "time": 9.5, "left": [True] * 5, "right": [False] * 5},
        ])
        self.assertEqual(flawless_out["roundWonType"], "endround.roundFlawless")

        # L5 died and was revived by Sage: still 5 alive at end, but deathsThisRound == 1 -> not Flawless.
        revived_winner_out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 4.0, "attacker": "R1", "victim": "L5"},
            {"type": "hud_alive", "time": 5.0, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L1", "victim": "R2"},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L2", "victim": "R3"},
            {"type": "kill_feed_candidate", "time": 9.0, "attacker": "L3", "victim": "R4"},
            {"type": "kill_feed_candidate", "time": 9.2, "attacker": "L4", "victim": "R5"},
            {"type": "round_won", "time": 9.3, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
        ])
        self.assertEqual(revived_winner_out["roundWonType"], "endround.round_win")
        self.assertTrue(revived_winner_out["left"][4]["isAlive"])
        self.assertEqual(revived_winner_out["left"][4]["deathsThisRound"], 1)

    def test_post_round_deaths_do_not_break_flawless_or_clutch(self):
        # Winning side kills all 5 enemies; 3s after round_won, spike blast kills L1 in post-round.
        out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "hud_alive", "time": 1.2, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 5.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L1", "victim": "R2"},
            {"type": "kill_feed_candidate", "time": 7.0, "attacker": "L2", "victim": "R3"},
            {"type": "kill_feed_candidate", "time": 8.0, "attacker": "L3", "victim": "R4"},
            {"type": "kill_feed_candidate", "time": 9.0, "attacker": "L4", "victim": "R5"},
            {"type": "round_won", "time": 9.1, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 250},
            {"type": "hud_alive", "time": 12.1, "left": [False, True, True, True, True], "right": [False] * 5},
            {"type": "kill_feed_candidate", "time": 12.1, "attacker": "R1", "victim": "L1"},
        ])
        self.assertEqual(out["roundWonType"], "endround.roundFlawless")
        self.assertEqual(out["left"][0]["deathsThisRound"], 0)
        self.assertTrue(out["left"][0]["isAlive"])

    def test_next_round_resets_and_closed_tab_guard_prevents_inflation(self):
        # Round 1: L1 gets 2 kills (Tab closed). Round 3 (after hud_score jump): Tab opens showing L1=5 total.
        # Only 1 kill occurred in Round 3's feed, so killsThisRound must be 1 (not 5!).
        # Then Round 3 ends cleanly, clockless hud_alive respawn at +7s resets into Round 4 shopping.
        left_r3 = [{"k": 5, "d": 0}, *zeros()[1:]]
        right_r3 = [{"k": 0, "d": 1}, *zeros()[1:]]
        out = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "round_clock", "time": 0.2, "seconds": 25},
            {"type": "round_clock", "time": 1.0, "seconds": 99},
            {"type": "kill_feed_candidate", "time": 5.0, "attacker": "L1", "victim": "R1"},
            {"type": "kill_feed_candidate", "time": 6.0, "attacker": "L1", "victim": "R2"},
            {"type": "round_won", "time": 7.0, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 7000},
            {"type": "round_clock", "time": 14.0, "seconds": 29},
            {"type": "hud_score", "time": 15.0, "score": [2, 0]},
            {"type": "hud_alive", "time": 16.0, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 20.0, "attacker": "L1", "victim": "R1"},
            {"time": 21.0, "board": {"left": left_r3, "right": right_r3}},
        ])
        self.assertEqual(out["left"][0]["killsThisRound"], 1)

        # Clockless respawn at +7s resets per-round stats into shopping.
        clockless_reset = run_scenario([
            {"type": "hud_score", "time": 0.1, "score": [0, 0]},
            {"type": "hud_alive", "time": 1.0, "left": [True] * 5, "right": [True] * 5},
            {"type": "kill_feed_candidate", "time": 5.0, "attacker": "L1", "victim": "R1"},
            {"type": "round_won", "time": 6.0, "score": [1, 0], "completed_round": 1, "winner_display_side": "left"},
            {"advance": 7000},
            {"type": "hud_alive", "time": 13.0, "left": [True] * 5, "right": [True] * 5},
        ])
        self.assertEqual(clockless_reset["roundPhase"], "shopping")
        self.assertEqual(clockless_reset["left"][0]["killsThisRound"], 0)
        self.assertEqual(clockless_reset["left"][0]["killedPlayerNames"], [])
        self.assertEqual(clockless_reset["right"][0]["deathsThisRound"], 0)


if __name__ == "__main__":
    unittest.main()

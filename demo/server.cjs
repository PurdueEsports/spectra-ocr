#!/usr/bin/env node
// Local preview. Run with Node and the installed dependencies of the patched VAL26 checkout.
const { createServer } = require("node:http");
const { existsSync, readFileSync } = require("node:fs");
const path = require("node:path");

const frontend = path.resolve(process.argv[2] || path.join(__dirname, "../work/Spectra-Frontend-VAL26"));
const port = Number(process.argv[3] || 48765);
const browser = path.join(frontend, "dist/spectra-frontend/browser");
if (!existsSync(path.join(browser, "index.html"))) {
  throw new Error("Build the patched VAL26 frontend before starting the demo.");
}
const express = require("express");
const { Server } = require("socket.io");
const app = express();
const server = createServer(app);
const io = new Server(server);
const origin = `http://127.0.0.1:${port}`;
const overlay = `/overlay?groupCode=DEMO&reader=${encodeURIComponent(origin + "/events")}`;
const fixture = JSON.parse(readFileSync(path.join(__dirname, "fixtures", "scoreboard.json"), "utf8"));
const hudOrder = [[4, 5, 3, 2, 1], [7, 9, 6, 10, 8]];
// The sample fixture's rows are scoreboard order. The demo roster is in portrait order.
const agents = {
  1: "Deadeye", 2: "Wraith", 3: "Clay", 4: "Thorne", 5: "Stealth",
  6: "Wushu", 7: "Deadeye", 8: "Smonk", 9: "Gumshoe", 10: "Hunter",
};
const names = ["Nori", "Quartz", "Talon", "Arc", "Keel", "Aster", "Flint", "Otter", "Ghost", "Hunter"];
const roster = {
  teams: hudOrder.map((order, teamIndex) => ({
    startsAttacking: teamIndex === 1,
    players: order.map(id => ({ id, name: names[id - 1], agent: agents[id] })),
  })),
};
const teams = [
  { teamName: "Northstar", teamTricode: "NTH", teamUrl: "/demo-logo/north.svg",
    spentThisRound: 0, isAttacking: false, roundsWon: 0, players: [] },
  { teamName: "Ember", teamTricode: "EMB", teamUrl: "/demo-logo/ember.svg",
    spentThisRound: 0, isAttacking: true, roundsWon: 0, players: [] },
];
const maps = [
  { type: "past", map: "Haven", left: { logo: teams[0].teamUrl, score: 13 },
    right: { logo: teams[1].teamUrl, score: 9 } },
  { type: "present", logo: "" },
  { type: "future", map: "Ascent" },
];
const production = {
  groupCode: "DEMO", isRanked: false, isRunning: false, roundNumber: 0, roundPhase: "LOBBY",
  agentSelectStartTime: 0, teams, spikeState: { planted: false, defused: false, detonated: false },
  map: "Lotus", showAliveKDA: false, switchRound: 13, firstOtRound: 25, attackersWon: false,
  timeoutState: { techPause: false, leftTeam: false, rightTeam: false, timeRemaining: 0 },
  toastInfo: { active: false, duration: 5000, title: "", message: "", eventLogoEnabled: false, selectedTeam: "none" },
  tools: {
    seriesInfo: { needed: 2, wonLeft: 1, wonRight: 0, mapInfo: maps },
    seedingInfo: { left: "", right: "" },
    tournamentInfo: { name: "Observer Reader Demo", logoUrl: "", backdropUrl: "" },
    timeoutDuration: 60, timeoutCancellationGracePeriod: 10, timeoutCounter: { max: 2, left: 2, right: 2 },
    sponsorInfo: { enabled: false, duration: 5000, sponsors: [] },
    watermarkInfo: { spectraWatermark: true, customTextEnabled: false, customText: "" },
    playercamsInfo: { enable: false, removeTricodes: false, identifier: "", secret: "", endTime: 0,
      enabledPlayers: [], listenIn: false },
    nameOverrides: { overrides: [] },
    roundWinBox: { type: "tournamentInfo", sponsors: [] }, agentSelectActive: false,
  },
};
const veto = {
  sessionIdentifier: "DEMO", organizationName: "Observer Reader Demo", isSupporter: false,
  teams: teams.map(({ teamName, teamUrl, teamTricode }) =>
    ({ name: teamName, tricode: teamTricode, url: teamUrl })),
  format: "bo3", availableMaps: ["Haven", "Lotus", "Ascent", "Bind"].map(name => ({ name })),
  selectedMaps: [{ name: "Bind", bannedBy: 0 }, { name: "Haven", pickedBy: 0 },
    { name: "Lotus", pickedBy: 1 }, { name: "Ascent" }],
  stage: "pick", actingTeamCode: "EMB", actingTeam: 1,
};

io.on("connection", socket => {
  socket.on("logon", raw => {
    let request;
    try {
      request = typeof raw === "string" ? JSON.parse(raw) : raw;
    } catch {
      return;
    }
    if (request?.groupCode === "DEMO") {
      socket.emit("logon_success");
      socket.emit("match_data", JSON.stringify(production));
    } else if (request?.sessionId === "DEMO") {
      socket.emit("session_data", veto);
    }
  });
});

app.get("/", (_request, response) => response.redirect(overlay));
app.get("/assets/config/config.json", (_request, response) => response.json({
  serverEndpoint: origin, mapbanEndpoint: origin, extrasEndpoint: origin, statsEndpoint: origin,
}));
app.get("/demo-logo/:name", (request, response) => {
  const glyph = request.params.name === "north.svg"
    ? '<path d="M48 13 58 38 83 48 58 58 48 83 38 58 13 48 38 38Z" fill="#46efd5"/>'
    : '<path d="M49 13c6 21 27 27 27 47a28 28 0 0 1-56 0c0-11 5-20 13-28 0 11 6 14 8 11 7-10 7-19 8-30Z" fill="#ff775e"/>';
  response.type("svg").send(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96"><rect x="3" y="3" width="90" height="90" rx="19" fill="#182438"/>${glyph}</svg>`);
});

function board(clock) {
  return {
    type: "scoreboard",
    data: {
      hud: { clock: { value: clock }, hud_left_score: { value: 2 }, hud_right_score: { value: 5 } },
      players: fixture.players.map((p, i) => ({
        ...p, name: { value: names[i] },
      })),
      round_history_candidates: fixture.round_history_candidates,
    },
  };
}
const sequence = [
  [0, { type: "reader_reset" }],
  [0, { type: "roster", roster }],
  [0, board("0:18")],
  [0.3, { type: "approximate_health", left: [1, 1, 1, 1, 1], right: [1, 1, 1, 1, 1] }],
  [7, board("1:39")],
  [8, { type: "approximate_health", left: [1, 0.8, 0.9, 1, 0.4], right: [1, 0.7, 1, 0.6, 0.2] }],
  [10, { type: "kill_feed_candidate", victim: "Keel", weapon: { value: "Vandal" } }],
  [12, { type: "spike_planted" }],
  [13, { type: "approximate_health", left: [0.6, 0.8, 0.9, 0.4, null], right: [0.9, 0.3, 1, 0.2, 0.2] }],
  [17, { type: "round_won", score: [2, 6], completed_round: 8, winner_display_side: "right" }],
  [22, { ...board("0:29"), data: { ...board("0:29").data, round_history_candidates: undefined } }],
];
app.get("/events", (_request, response) => {
  response.set({ "Content-Type": "text/event-stream", "Cache-Control": "no-cache", "X-Accel-Buffering": "no" });
  response.flushHeaders();
  const timers = sequence.map(([seconds, event]) => setTimeout(() => {
    response.write(`data: ${JSON.stringify({ time: seconds, ...event })}\n\n`);
  }, seconds * 1000));
  const heartbeat = setInterval(() => response.write(": keepalive\n\n"), 10000);
  response.on("close", () => {
    timers.forEach(clearTimeout);
    clearInterval(heartbeat);
  });
});
app.use(express.static(browser));
app.get("*", (_request, response) => response.sendFile(path.join(browser, "index.html")));
server.listen(port, "127.0.0.1", () => console.log(`Demo ready: ${origin}${overlay}`));

// Read the same match snapshot and HUD team order as the VAL26 overlay.
const { readFileSync } = require("node:fs");
const path = require("node:path");

const [frontend, configPath, group] = process.argv.slice(2);
const groupCode = group.trim().toUpperCase();
const { serverEndpoint } = JSON.parse(readFileSync(configPath, "utf8").replace(/^\uFEFF/, ""));
const { io } = require(path.join(frontend, "node_modules", "socket.io-client"));
const socket = io(serverEndpoint, { autoConnect: false, reconnection: false, timeout: 7000 });

function finish(error, names) {
  clearTimeout(deadline);
  socket.disconnect();
  if (error) {
    console.error(error);
    process.exitCode = 1;
  } else {
    console.log(JSON.stringify(names));
  }
}

const deadline = setTimeout(() => finish(`No team names arrived from Spectra group ${groupCode}.`), 8000);
socket.on("connect", () => socket.emit("logon", JSON.stringify({ groupCode })));
socket.once("logon_fail", () => finish(`Spectra did not accept group ${groupCode}.`));
socket.once("connect_error", () => finish("Could not connect to the configured Spectra server."));
socket.on("match_data", (raw) => {
  try {
    const match = typeof raw === "string" ? JSON.parse(raw) : raw;
    if (match.groupCode && match.groupCode.toUpperCase() !== groupCode) return;
    const names = match.teams?.map((team) => team.teamName?.trim());
    if (names?.length === 2 && names.every(Boolean) && names[0] !== names[1]) {
      finish(null, names);
    }
  } catch {
    finish("Spectra returned an unreadable match snapshot.");
  }
});
socket.connect();

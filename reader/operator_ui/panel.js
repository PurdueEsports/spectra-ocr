const element = id => document.getElementById(id);
const configForm = element("config");
const messages = element("message");
let busy = false;
let running = false;
let review = null;
let mapReady = false;

function report(message, error = false) {
  messages.textContent = message;
  messages.dataset.error = error;
}

async function request(path, body, contentType = "application/json") {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": contentType },
    body: contentType === "application/json" ? JSON.stringify(body) : body,
  });
  const message = await response.json();
  if (!response.ok) throw new Error(message.error || `Request failed (${response.status})`);
  return message;
}

function updateButtons() {
  for (const id of ["start", "new-map", "stop", "capture", "upload", "check", "save-settings", "save-roster"]) {
    element(id).disabled = busy;
  }
  element("start").disabled ||= running;
  element("new-map").disabled ||= running;
  element("stop").disabled ||= !running;
  element("capture").disabled ||= running;
  element("map-choice").disabled = element("apply-map").disabled = busy || !mapReady;
}

function perform(action, description) {
  return async event => {
    event?.preventDefault();
    if (busy) return;
    busy = true;
    updateButtons();
    report(description);
    try {
      await action();
    } catch (error) {
      report(error.message, true);
    } finally {
      busy = false;
      updateButtons();
    }
  };
}

function renderConfig(config) {
  for (const [key, value] of Object.entries(config)) {
    const field = configForm.elements.namedItem(key);
    if (field.type === "checkbox") field.checked = value;
    else field.value = value;
  }
}

async function loadCurrentMap() {
  mapReady = false;
  updateButtons();
  const { map, options } = await request("/api/current-map");
  const field = element("map-choice");
  field.replaceChildren(new Option("Use Spectra map", ""),
    ...options.map(name => new Option(name, name)));
  field.value = map ?? "";
  element("map-status").textContent = options.length
    ? (map ? `Saved override: ${map}` : "Using the Spectra map.")
    : "Set the VAL26 asset directory to load map choices.";
  mapReady = true;
  updateButtons();
}

function renderStatus(status) {
  running = status.running;
  const failure = !status.stopped_by_operator && Boolean(status.reader_exit);
  const badge = element("session-badge");
  badge.dataset.running = running;
  badge.textContent = running ? "Reader running" : failure ? "Reader exited with error" : "Reader stopped";
  element("score").textContent = status.score?.join(" – ") ?? "—";
  element("board").textContent = status.board_visible === null ? "—" : status.board_visible ? "Open" : "Closed";
  element("age").textContent = status.last_event_age === null ? "—" : `${status.last_event_age.toFixed(1)} s ago`;
  for (const [id, type] of [["wins", "round_won"], ["kills", "kill_feed_candidate"], ["plants", "spike_planted"]]) {
    element(id).textContent = status.counts[type] ?? 0;
  }
  element("active-roster").textContent = status.roster ?? "—";
  const relay = element("relay");
  relay.textContent = status.relay_error ?? status.relay_url ?? "—";
  relay.classList.toggle("error", Boolean(status.relay_error));
  renderOverlay(status.overlay, status.clients);
  const graphic = element("postgame-status");
  graphic.textContent = status.postgame?.message ?? "—";
  graphic.classList.toggle("error", Boolean(status.postgame?.error));
  const graphicLink = element("postgame-link");
  graphicLink.hidden = !status.postgame_url;
  if (status.postgame_url) graphicLink.href = status.postgame_url;
  element("events").textContent = status.events.map(event => {
    const kill = typeof event.attacker === "string" && typeof event.victim === "string"
      ? `${event.attacker} → ${event.victim}` : event.victim;
    const detail = event.score?.join("–") ?? kill ??
      (event.visible === undefined ? "" : event.visible ? "open" : "closed");
    return `${event.time?.toFixed(2) ?? "—"} s  ${event.type.replaceAll("_", " ")} ${detail}`.trimEnd();
  }).join("\n") || "Waiting for events.";
  element("logs").textContent = status.logs.join("\n") || "No logs yet.";
  lockSettings(status);
  updateButtons();
}

// Other PCs can operate the panel, but the server only lets this PC change
// paths and server settings. Read-only fields still submit their values.
function lockSettings(status) {
  if (status.local === undefined) return;
  for (const key of status.local_settings) {
    configForm.elements.namedItem(key).readOnly = !status.local;
  }
  element("settings-note").hidden = status.local;
}

function renderOverlay(overlay, clients) {
  const note = element("overlay-note");
  note.classList.toggle("error", !overlay.running);
  note.textContent = !overlay.running
    ? overlay.error ?? "The overlay server is stopped."
    : overlay.url.startsWith("http://127.0.0.1")
      ? "Serving on this PC only. Set this PC's LAN IP in Reader settings so vMix on another PC can load it."
      : "Add each link as a vMix Browser input.";
  for (const key of ["match", "postgame"]) {
    element(`overlay-${key}`).textContent = overlay[key] ?? "—";
    document.querySelector(`[data-copy="overlay-${key}"]`).hidden = !overlay[key];
  }
  element("clients").textContent = clients;
}

for (const button of document.querySelectorAll("[data-copy]")) {
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(element(button.dataset.copy).textContent);
      report("Link copied.");
    } catch {
      report("Select the link text and copy it manually.", true);
    }
  });
}

function select(label, options, value) {
  const field = document.createElement("select");
  field.setAttribute("aria-label", label);
  const placeholder = new Option(label, "");
  placeholder.disabled = true;
  field.add(placeholder);
  for (const [text, key] of options) field.add(new Option(text, key));
  field.value = value ?? "";
  field.required = true;
  return field;
}

// Agent icons are named by Riot's internal codenames. Show the in-game name;
// unknown codenames fall back to the codename itself. Keys are lowercase.
const AGENT_NAMES = {
  sarge: "Brimstone", pandemic: "Viper", wraith: "Omen", killjoy: "Killjoy", gumshoe: "Cypher",
  hunter: "Sova", thorne: "Sage", apollo: "Phoenix", phoenix: "Phoenix", wushu: "Jett",
  woosh: "Jett", hawk: "Jett", vampire: "Reyna", clay: "Raze", breach: "Breach", guide: "Skye",
  stealth: "Yoru", stealthboi: "Yoru", rift: "Astra", grenadier: "KAY/O", deadeye: "Chamber",
  sprinter: "Neon", bountyhunter: "Fade", mage: "Harbor", aggrobot: "Gekko", cable: "Deadlock",
  sequoia: "Iso", smonk: "Clove", nox: "Vyse", cashew: "Tejo", terra: "Waylay", pine: "Veto",
  iris: "Miks", paprika: "Hush",
};
const agentName = key => AGENT_NAMES[key?.toLowerCase()] ?? key;
const agentOptions = keys => keys.map(key => [agentName(key), key])
  .sort((a, b) => a[0].localeCompare(b[0]));

function clearReview() {
  review = null;
  element("preview").hidden = element("review").hidden = true;
}

function showReview(result) {
  review = result;
  element("preview").src = result.preview;
  element("preview").hidden = false;
  element("review").hidden = false;
  if (result.kind === "hud") {
    showHudReview(result);
    return;
  }
  const slots = result.cards.map((card, index) => {
    const row = document.createElement("div");
    row.className = "slot";
    const position = document.createElement("span");
    position.textContent = `${card.side} ${card.select_slot}`;
    const players = result.roster.teams[index < 5 ? 0 : 1].players.map(p => [p.name, p.id]);
    const player = select("Player", players, card.name_match === "exact" ? card.player_id : null);
    player.className = "player";
    const agent = select("Agent", agentOptions(result.agents), card.agent.value);
    agent.className = "agent";
    const evidence = document.createElement("small");
    const names = Object.entries(card.name_candidates).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([name]) => name);
    const guess = card.name_match === "fuzzy" ? `Suggested player ${card.player_name}. ` : "";
    const portrait = card.agent.candidates[0];
    evidence.textContent = `${guess}OCR: ${names.join(" / ") || "unreadable"}. Portrait: ${agentName(portrait.agent)} (${portrait.similarity.toFixed(2)}).`;
    row.append(position, player, agent, evidence);
    return row;
  });
  element("slots").replaceChildren(...slots);
  report("Review the ten cards. Fuzzy names need a manual selection.");
}

const MATCHES = {
  exact: "Roster match", fuzzy: "Close roster match, check it", elimination: "Only roster player left",
  "roster order": "From roster order, check it", unmatched: "New name, check spelling",
};

// In-game review: slots in HUD order. Names are free text, so a missed roster
// player can be typed in; names already in the roster keep their IDs.
function showHudReview(result) {
  const names = document.createElement("datalist");
  names.id = "roster-names";
  for (const team of result.roster.teams) for (const p of team.players) names.append(new Option(p.name));
  const teamLabel = index => `Roster team ${index + 1}${result.roster.teams[index].name ? ` (${result.roster.teams[index].name})` : ""}`;
  const options = document.createElement("div");
  options.className = "field-grid";
  const leftTeam = select("Left HUD team", [[teamLabel(0), "0"], [teamLabel(1), "1"]], String(result.roster_teams[0]));
  leftTeam.id = "left-team";
  const started = select("Left team started on", [["Attack", "true"], ["Defense", "false"]],
    result.left_starts_attacking === null ? null : String(result.left_starts_attacking));
  started.id = "left-start";
  for (const [text, field] of [["Left HUD team", leftTeam], ["Left team started on", started]]) {
    const label = document.createElement("label");
    label.append(text, field);
    options.append(label);
  }
  const rows = result.slots.map(slot => {
    const row = document.createElement("div");
    row.className = "slot";
    const position = document.createElement("span");
    position.textContent = `${slot.side} ${slot.slot}`;
    const name = document.createElement("input");
    name.className = "name";
    name.required = true;
    name.setAttribute("list", "roster-names");
    name.setAttribute("aria-label", "Player name");
    name.value = slot.name ?? "";
    const agent = select("Agent", agentOptions(result.agents), slot.agent.value);
    agent.className = "agent";
    const evidence = document.createElement("small");
    const ocr = Object.entries(slot.name_candidates).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([text]) => text);
    const portrait = slot.agent.candidates[0];
    evidence.textContent = [
      slot.name_match ? MATCHES[slot.name_match] : "No Tab row matched",
      slot.tab_row ? `Tab row ${slot.tab_row}, OCR: ${ocr.join(" / ") || "unreadable"}` : "",
      `Portrait: ${agentName(portrait.agent)} (${portrait.similarity.toFixed(2)})`,
    ].filter(Boolean).join(". ") + ".";
    row.append(position, name, agent, evidence);
    return row;
  });
  element("slots").replaceChildren(names, options, ...rows);
  report(result.board
    ? "Review the ten HUD slots. Type any name the OCR couldn't read."
    : "No Tab board found, so names follow the roster order. Check each one, or retry holding Tab.");
}

element("check").addEventListener("click", perform(async () => {
  const checks = await request("/api/check", {});
  element("checks").replaceChildren(...checks.map(check => {
    const row = document.createElement("li");
    row.textContent = `${check.label} — ${check.detail}`;
    row.classList.toggle("error", !check.ok);
    return row;
  }));
  element("setup-results").hidden = false;
  report(checks.every(check => check.ok) ? "Setup check passed." : "Review the highlighted setup checks.");
}, "Checking setup…"));

element("start").addEventListener("click", perform(async () => {
  renderStatus(await request("/api/start", {}));
  report("Reader start requested. Watch the status and logs.");
}, "Starting reader…"));

element("new-map").addEventListener("click", perform(async () => {
  renderStatus(await request("/api/start", { new_map: true }));
  report("New map started. Previous gameplay stats cleared.");
}, "Starting new map…"));

element("stop").addEventListener("click", perform(async () => {
  renderStatus(await request("/api/stop", {}));
  report("Reader stopped.");
}, "Stopping reader…"));

element("current-map").addEventListener("submit", perform(async () => {
  const { map, sent } = await request("/api/current-map", {
    map: element("map-choice").value || null,
  });
  const summary = map ? `Current map set to ${map}.` : "Using the Spectra map.";
  element("map-status").textContent = summary;
  report(sent ? summary : `${summary} Takes effect on the next reader start.`);
}, "Updating current map…"));

element("screen").addEventListener("change", () => {
  element("screen-hint").hidden = element("screen").value !== "hud";
});

element("capture").addEventListener("click", event => perform(async () => {
  clearReview();
  showReview(await request("/api/capture", { screen: element("screen").value }));
}, element("screen").value === "hud"
  ? "Switch to the game and hold Tab. Capture starts in 3 seconds."
  : "Switch to the agent-select screen. Capture starts in 3 seconds.")(event));

element("upload").addEventListener("change", perform(async () => {
  const file = element("upload").files[0];
  if (!file) return;
  clearReview();
  try {
    showReview(await request(`/api/upload?screen=${element("screen").value}`, file,
      file.type || "application/octet-stream"));
  } finally {
    element("upload").value = "";
  }
}, "Matching screenshot…"));

element("review").addEventListener("submit", perform(async () => {
  if (!review) return;
  const rows = Array.from(element("slots").querySelectorAll(".slot"));
  const body = review.kind === "hud"
    ? {
        players: rows.map(row => ({ name: row.querySelector(".name").value, agent: row.querySelector(".agent").value })),
        roster_teams: element("left-team").value === "1" ? [1, 0] : [0, 1],
        left_starts_attacking: element("left-start").value === "true",
      }
    : rows.map(row => ({
        player_id: Number(row.querySelector(".player").value),
        agent: row.querySelector(".agent").value,
      }));
  const saved = await request("/api/roster", body);
  configForm.elements.namedItem("roster").value = saved.path;
  report(saved.next_start
    ? `Roster saved for next start: ${saved.path}`
    : `Roster saved and sent to the overlay: ${saved.path}`);
}, "Saving roster…"));

configForm.addEventListener("submit", perform(async () => {
  const config = Object.fromEntries(new FormData(configForm));
  for (const key of ["adapter", "display", "fps", "relay_port", "overlay_port"]) config[key] = Number(config[key]);
  config.postgame_enabled = configForm.elements.namedItem("postgame_enabled").checked;
  renderConfig(await request("/api/config", config));
  await loadCurrentMap();
  clearReview();
  await refresh();
  report("Settings saved. Reader changes apply on the next start.");
}, "Saving settings…"));

async function refresh() {
  try {
    renderStatus(await request("/api/status"));
  } catch (error) {
    report(error.message, true);
  }
}
request("/api/config").then(renderConfig).catch(error => report(error.message, true));
loadCurrentMap().catch(error => report(error.message, true));
refresh();
setInterval(refresh, 1500);

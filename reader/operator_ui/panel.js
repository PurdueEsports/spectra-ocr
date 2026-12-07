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
  relay.textContent = status.relay_error ?? `http://127.0.0.1:${status.relay_port}/events`;
  relay.classList.toggle("error", Boolean(status.relay_error));
  renderOverlay(status.overlay, status.clients);
  const graphic = element("postgame-status");
  graphic.textContent = status.postgame?.message ?? "—";
  graphic.classList.toggle("error", Boolean(status.postgame?.error));
  const graphicLink = element("postgame-link");
  graphicLink.hidden = !status.postgame_url;
  if (status.postgame_url) graphicLink.href = status.postgame_url;
  element("events").textContent = status.events.map(event => {
    const detail = event.score?.join("–") ?? event.victim ??
      (event.visible === undefined ? "" : event.visible ? "open" : "closed");
    return `${event.time?.toFixed(2) ?? "—"} s  ${event.type.replaceAll("_", " ")} ${detail}`.trimEnd();
  }).join("\n") || "Waiting for events.";
  element("logs").textContent = status.logs.join("\n") || "No logs yet.";
  updateButtons();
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

function clearReview() {
  review = null;
  element("preview").hidden = element("review").hidden = true;
}

function showReview(result) {
  review = result;
  element("preview").src = result.preview;
  element("preview").hidden = false;
  element("review").hidden = false;
  const slots = result.cards.map((card, index) => {
    const row = document.createElement("div");
    row.className = "slot";
    const position = document.createElement("span");
    position.textContent = `${card.side} ${card.select_slot}`;
    const players = result.roster.teams[index < 5 ? 0 : 1].players.map(p => [p.name, p.id]);
    const player = select("Player", players, card.name_match === "exact" ? card.player_id : null);
    player.className = "player";
    const agent = select("Agent", result.agents.map(name => [name, name]), card.agent.value);
    agent.className = "agent";
    const evidence = document.createElement("small");
    const names = Object.entries(card.name_candidates).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([name]) => name);
    const guess = card.name_match === "fuzzy" ? `Suggested player ${card.player_name}. ` : "";
    const portrait = card.agent.candidates[0];
    evidence.textContent = `${guess}OCR: ${names.join(" / ") || "unreadable"}. Portrait: ${portrait.agent} (${portrait.similarity.toFixed(2)}).`;
    row.append(position, player, agent, evidence);
    return row;
  });
  element("slots").replaceChildren(...slots);
  report("Review the ten cards. Fuzzy names need a manual selection.");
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

element("capture").addEventListener("click", perform(async () => {
  clearReview();
  showReview(await request("/api/capture", {}));
}, "Switch to the agent-select screen. Capture starts in 3 seconds."));

element("upload").addEventListener("change", perform(async () => {
  const file = element("upload").files[0];
  if (!file) return;
  clearReview();
  try {
    showReview(await request("/api/upload", file, file.type || "application/octet-stream"));
  } finally {
    element("upload").value = "";
  }
}, "Matching screenshot…"));

element("review").addEventListener("submit", perform(async () => {
  if (!review) return;
  const assignments = Array.from(element("slots").children).map(row => ({
    player_id: Number(row.querySelector(".player").value),
    agent: row.querySelector(".agent").value,
  }));
  const saved = await request("/api/roster", assignments);
  configForm.elements.namedItem("roster").value = saved.path;
  report(`Roster saved for next start: ${saved.path}`);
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

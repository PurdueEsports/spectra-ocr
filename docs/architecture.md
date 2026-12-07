# Spectra OCR engineering guide

The reader turns a VALORANT observer frame into gameplay observations. The VAL26
frontend combines them with the production configuration from Spectra. The
reader uses pixels and a manually ordered roster. It currently makes no Riot
API calls.

## Data flow

```mermaid
flowchart LR
    Capture["Observer capture or video"] --> Reader["OpenCV and Tesseract reader"]
    Reader -->|"JSONL on stdout"| Feed["Operator panel LiveFeed"]
    Roster["Manual or reviewed roster"] --> Feed
    Feed --> Relay["SSE relay :8765"]
    Feed --> Server["LAN overlay server :8080"]
    Server -->|"Overlay files and /events"| Merge["VAL26 ObserverReaderState"]
    Spectra["Spectra Client and Server"] -->|"Teams, branding, and series state"| Merge
    Merge --> Overlay["VAL26 match overlay"]
    Veto["Spectra map-ban socket"] --> Overlay
```

| File | What to look for |
| --- | --- |
| [`reader/live_broadcast_reader.py`](../reader/live_broadcast_reader.py) | Capture loop, scoreboard scheduling, persistent OCR, and time-sensitive event detectors |
| [`reader/extract_broadcast_frame.py`](../reader/extract_broadcast_frame.py) | Crop coordinates, field formats, weapon and armor masks, and round-history icons |
| [`reader/agent_select.py`](../reader/agent_select.py) | Agent-select portrait and player-label matching for roster preparation, and the `PortraitCache` used for Tab-row agents |
| [`reader/hud_roster.py`](../reader/hud_roster.py) | In-game roster recovery from the top-bar portraits and the Tab scoreboard |
| [`reader/reader_relay.py`](../reader/reader_relay.py) | Roster validation, the `LiveFeed` cache and fan-out, timed replay via Server-Sent Events, and the standalone relay CLI |
| [`reader/overlay_server.py`](../reader/overlay_server.py) | LAN server for vMix: the built overlay with SPA fallback, `/events` from the feed, and `/postgame` |
| [`reader/operator_panel.py`](../reader/operator_panel.py) | Local browser controls, the reader subprocess, the in-process relay and overlay server, diagnostics, and roster review |
| [`reader/project.py`](../reader/project.py) | Default paths and ports, the pinned VAL26 commit, and the overlay build stamp |
| [`spectra.py`](../spectra.py) | Launcher: setup, start, doctor, demo, replay and test |
| [`integrations/val26/observer-reader.patch`](../integrations/val26/observer-reader.patch) | Frontend subscription, state merge, and display changes |
| [`demo/server.cjs`](../demo/server.cjs) | Mock Spectra Socket.IO server, timed reader events or a forwarded live relay, and demo HTTP routes |
| [`tests/`](../tests) | Standard-library `unittest` suite for the HUD detectors, relay, overlay server, panel and launcher helpers |

### Processes and ports

`python spectra.py start` runs one operator panel process. That process owns:

| Server | Default bind | Purpose |
| --- | --- | --- |
| Panel UI | `0.0.0.0:8766` | Operator controls. Any host can operate the reader; only this PC can change paths and server settings. |
| Relay | `0.0.0.0:8765` | The same SSE stream as the standalone relay, for the demo's `--relay-port`, post-game lookups and `curl`. |
| Overlay server | LAN IP from settings (every interface when blank), port 8080 | Serves vMix the built overlay, `/events`, `/postgame` and `/postgame/latest.png`. |

Every server listens on all IPv4 interfaces by default (`project.BIND_HOST`).
The panel has no login. Any host that can reach port 8766 can start and stop
the reader, set the current map, prepare the roster, run the setup check and
change general settings. Settings in `LOCAL_SETTINGS` (file and program paths,
the replay video, ports and the LAN IP) can only be changed from a loopback
client, judged by the connection's address rather than its headers. Other
hosts see those fields as read-only and get a 403 if they submit a change. The
panel also rejects a POST whose `Origin` doesn't match its `Host`, so another
website open in an operator's browser can't drive it.

The reader runs as a subprocess. The panel reads the reader's stdout into a
`LiveFeed`, so the relay and the overlay server share one cache and history. The
servers keep running between reader sessions, which means current-map changes
and held state reach the overlay while no reader runs.

All three servers use `ExclusiveServer`. On Windows it sets
`SO_EXCLUSIVEADDRUSE`, because plain `SO_REUSEADDR` there would let a second
panel or another server share a port without an error. A port conflict is reported in
the panel and in `doctor`.

Setup writes `spectra-ocr-build.json` next to the built overlay directory. The
file records the patch digest and the commit, and the panel's **Overlay build**
check compares it with the current patch. That check warns when the patch has
changed since the last build.

## Agent-select roster preparation

Capture a still once the picks are locked. The matcher uses only the ten side
cards. It compares the portrait crops to the existing Spectra agent icons at
several sizes and in both orientations. It OCRs each name strip and resolves
candidates against the roster for that side. Use `"agent": "Unknown"` in the
manual input roster for picks that haven't been entered yet.

```bash
python reader/agent_select.py captures/agent-select.png --roster roster.local.json
```

The JSON report includes side, top-to-bottom select slot, name candidates, and
ranked agent suggestions. The
[default crop profile](../reader/templates/agent-select-side-columns.json) is
calibrated to the supplied 1024×576 broadcast reference. Use `--layout` for a
different HUD. Set `reference_size` to the calibration image's width and height,
then enter five `portrait` and `name` boxes for each column as
`[left, top, right, bottom]` pixel coordinates. The matcher scales those boxes
to the input dimensions. The top banner and center graphic are outside the
default crops.

To save a separate roster after reviewing the report, add
`--write-roster captures/roster-map1.json`. Ambiguous matches and duplicate IDs
block writing. For an unreadable name whose identity you've confirmed, pass
`--confirm-slot left:5:42`, where 5 is the top-to-bottom *select* slot and 42
is the player's roster ID. Repeat the flag for other cards as needed.
`--allow-fuzzy` permits the reported fuzzy name suggestions at write time.
The exported roster preserves player order, IDs, aliases, and starting sides.
Verify in-game HUD order separately before using the roster, since the select
slot order is specific to that screen. The matcher does not detect pick-lock
status or modify the relay mid-map.

### In-game roster

If agent select was missed, the roster can be filled from a 16:9 in-game frame
with Tab held. In the panel's **Roster** card, set **Screen** to **In game**.
Then capture with the reader stopped, or load a screenshot while it runs.

- **Agents.** They come from the ten top-bar portraits, which share their
  centers with the HUD health bars. The result is in HUD order: left/right,
  slots 1–5.
- **Names.** They come from the Tab board, located with `PurdueBoardDetector`.
  Each Tab row's portrait is matched against the agents of one HUD side, and
  the best agent assignment joins the rows to HUD slots. The two Tab groups are
  paired with HUD sides by the summed join score. Row tint breaks near-ties.
  Tab sorts by score, so row order itself carries no meaning.
- **Roster matching.** OCR'd names are matched against every roster player.
  The roster team for each HUD side is chosen by majority vote. A single
  unmatched slot gets the one remaining player of that team, reported as
  `elimination`. Without a Tab board, names fall back to roster order.
- **Starting side.** It is not inferred. In player POV, tint means ally or
  enemy rather than attack or defense, so the operator confirms it in the
  review.

Saving writes the roster file and keeps the IDs and aliases of known players.
New names get fresh IDs. If a reader is running, the panel applies the roster
immediately: it sends a `roster` event to the overlay and updates the map key,
so a restart still resumes the current map.

```bash
python reader/hud_roster.py captures/tab.png --roster roster.local.json
```

A read takes about 15 seconds. Names Tesseract can't read, such as Hangul,
need typing in the review unless elimination resolves them.

## Capture and recognition

The live reader accepts an OpenCV camera index, a video path, or a Windows
DXcam display index via `--desktop`. For camera and desktop input, `time` is
elapsed monotonic time since capture started. The operator panel keeps the same
origin across reader restarts on one map, so later captures keep their ordering.
For video input it is the
frame index divided by the reported FPS. This assumes a constant frame rate for
recorded timing.

- **Scoreboard.** The Purdue layout finds the board header with a Laplacian
  template match and passes the measured offset into the crop reader. The
  match cutoff is 0.25. A VALORANT replay Tab board scored 0.33 and a buy-phase
  control frame 0.07, both from compressed 1080p screenshots. The credits crop
  includes the centered ¤ symbol and blanks it before OCR, because Tesseract
  otherwise reads it as a leading digit, for example ¤ 100 as 2100. It
  schedules at most one OCR job at a time, with `--scoreboard-hz` as an upper
  limit. Once the header is gone, the reader stops publishing scoreboard
  snapshots. The older `broadcast` layout uses fixed geometry without that
  visibility gate. Its rows place attack on top. On the Purdue board each row
  keeps one team for the whole map, but its tint, label, and past round icons
  follow the current side: teal for defense, red for attack. The extractor
  compares the red tint of the first and sixth player rows to find the
  attacking row, keeps score memory keyed by row position, and relabels the
  scores after halftime. Changes to viewer settings or HUD layout can
  invalidate those assumptions.
- **Text and icons.** The live reader keeps Tesseract loaded, caches identical
  cell masks, and retries low-confidence reads at another threshold. The
  still-image tool uses a separate multi-pass OCR path, so its results can
  differ. Equipment and round history use template matching against the
  supplied Spectra assets. A detection's similarity and review flag describe
  the reading. Neither is a calibrated probability.
- **Fast events.** Spike and kill-feed detection run independently of Tab and
  of the scoreboard worker. The spike detector confirms two consecutive
  matches. Its red mask requires r - g above 70 and r - b above 60. The icon
  measures above 130, while warm backgrounds such as Summit's tan walls reach
  44 and 72 and flooded the earlier 30/25 mask. Three plant screenshots score
  0.81 to 0.88 against the 0.60 cutoff, and HUD and lobby controls stay at or
  below 0.29. In Purdue mode, the kill feed tracks a row across slots and waits
  for four matching frames before emitting a candidate. The victim's colour
  must appear somewhere in the last stretch before the portrait (x 395–455 of
  the 506-px feed strip). A single column at 450 rejected most red-killer
  rows, because teal victim halves fade to dark next to the portrait; on a
  two-minute replay recording it caught 7 of 14 kills, and the range catches
  all 14. Its weapon templates
  are mirrored relative to the scoreboard. `--kill-names` attempts attacker and
  victim OCR on the event crops (`attacker_crop_1080p` and `victim_crop_1080p`),
  using each pixel's darkest channel rather than gray. A teal banner converts to
  gray ~154, above the 145 name threshold, so teal banners otherwise read as "|"
  and never resolved. For these
  checks without scheduling scoreboard OCR, use `--events-only`. The round-win and kill-name flags still use Tesseract.
- **Round wins.** With `--round-wins`, a dedicated OCR engine samples the two
  top-HUD score digits on an interval of roughly 50 ms. Three matching,
  unflagged samples establish a score. A single-point increase emits
  `round_won`. Larger jumps or resets reacquire a baseline without generating
  a winner. The score detector identifies a win before the result banner
  finishes animating. Tesseract misses the thin score strokes, notably a lone
  0 and 11, at any threshold, so score digits are scaled 3x, thresholded at
  205, and thickened with a 5x5 dilation before single-line OCR. That read all
  14 scores on seven 1080p HUD screenshots, against 9 before, and non-HUD
  screenshots produced only flagged reads. Missed wins also stall the
  frontend's buy-phase switch, which waits for a confirmed win.
- **Health bars.** `--health-bars` samples each slot around 10 times per second
  and confirms a changed value across consecutive samples. It returns fill
  fractions in 10% steps. Missing or unreadable fill is `null` and supplies no
  death information. Live snapshots omit the observed player's exact HP. The
  bar spans y 76-81 at 1080p. Remaining HP is white (about 250), or red when
  low; lost HP leaves a light grey track (about 209) to its right, so white
  must clear `WHITE = 225`. When the track shows, the fill is measured against
  the whole bar; otherwise against `FULL_WIDTH` (36 px, since full white fills
  measure 35-38 px). A 1080p capture with Sage at 33 HP and Fade at 40 HP reads
  0.3 and 0.4. Recalibrate from a frame where every player has full HP.
- **Deaths.** On the Purdue layout `HudDeathDetector` checks each top-bar
  portrait (y 26-70 at 1080p, 44 px wide) every 0.2 s. A dead player's portrait
  is a flat silhouette in the team's side colour: grey-level spread 7-9 against
  39-63 for live portraits on one 1080p frame and three 1024x576 frames.
  Spread under 16 with a bright, tinted mean is dead, over 28 is alive, and
  anything else, or all ten slots flat at once, is unknown. This catches
  deaths the kill feed can't name, such as a Korean victim name that OCR reads
  as "EHUGA". It hasn't been replayed against a recording yet.

Fast events can arrive before a scoreboard snapshot taken at an earlier time.
Preserve the frame timestamps as they pass between the reader, relay, and overlay.

## Event contract

The stream is one JSON object per line. The relay sends each object as one
`data:` message on `/events`. Live messages have a `type` and a
capture-time `time` field in seconds. Relay-generated roster and reset messages
can omit `time`.

| Event | Payload and interpretation |
| --- | --- |
| `scoreboard` | `data.hud`, `data.players`, and `data.round_history_candidates`. Text cells carry `value`, OCR `votes`, and `review`. Icon cells carry `value`, similarity-ranked `candidates`, and `review`. `armor_icon` is `"None"` when the shield cell is blank (no shield), and `null` only when an icon is there but unmatched. On the Purdue layout each row also has an `agent` icon cell read from its portrait, and `portrait_matches` counts full portrait matches (cache misses) for that board. Each Purdue row also has a `spike` cell: `value` is `true` when the white spike icon sits left of the portrait, `false` when it clearly doesn't, and `null` when unclear, with its `similarity`. Unresolved values can be `null`. |
| `scoreboard_visibility` | Boolean `visible`. Useful for checking Tab detection independently of the frontend's buy/combat phase. |
| `round_clock` | Confirmed Purdue top-HUD countdown in whole `seconds`, or `null` when the clock becomes unreadable. Captured independently of Tab. |
| `round_won` | `previous_score` and `score` in HUD left/right order, `winner_display_side`, `completed_round`, and `source: "hud_score"`. This event contains the winning display side. The win reason can come later from the scoreboard. |
| `hud_score` | Confirmed `score` in HUD left/right order on startup or after a score jump, with current planted-spike evidence. No winner is inferred. Once a score is established, any change other than one point on one side must read the same for 2 s (`RoundWinDetector.JUMP_HOLD`); unreadable frames don't restart that wait. This stops a brief misread such as 4 → 9 from reaching the overlay, which never lowers a score. |
| `spike_planted`, `planted_indicator_cleared` | Planted icon appearance and clearance. Clearance can be caused by a confirmed round win or the icon remaining absent. Use round-history evidence to distinguish a detonation from a defuse. |
| `spike_carrier` | Purdue top bar. `display_side` and `slot` (1-5, HUD order) of the slot with the white spike icon below its health bar, plus `similarity`; both `null` once no slot shows it (dropped, planted, or carrier dead). Sent on each change after three agreeing reads 0.2 s apart. Two icons or bright scenery that floods a slot count as unclear and keep the last state. The overlay maps the slot through the roster and shows the carrier only while that team attacks, the player is alive, and the spike isn't planted. Without these events it falls back to the Tab rows' `spike` cells. |
| `kill_feed_candidate` | Candidate weapon match. Purdue provides a slot, killer color, `victim_crop_1080p`, and (when located left of the weapon icon) `attacker_crop_1080p`; `--kill-names` can add `attacker`, `attacker_review`, `victim`, and `victim_review`. A candidate may still lack a roster match. |
| `hud_alive` | Purdue top bar. `left` and `right`, five slots each in HUD order: `true` for a detailed portrait, `false` for a dead player's flat team-tinted silhouette, `null` until a slot has been confirmed. Sent on each change after three agreeing reads 0.2 s apart. The overlay maps slots through the roster and applies only `true`/`false`, so a revive clears a death and the kill feed still greys players out first. |
| `approximate_health` | `left` and `right`, five slots each. Values are fractions from 0 to 1 or `null`. |
| `reader_reset`, `roster` | Clears reader state or provides stable numeric IDs, names, agent asset keys, and the initial attacker team. See the [example roster](../examples/roster.json). |
| `current_map` | Operator-selected current map asset name, or `map: null` to use the Spectra value. Independent of capture timestamps and gameplay resets. |

In live mode the relay caches the latest board snapshot, HUD clock and score,
HP state, round win, spike carrier, top-bar alive state, and spike state for new subscribers. It sends a reset and optional roster on
connection. Reconnects don't replay the full kill history. End of stdin resets
the live feed. Replay mode starts each client at the beginning of the requested
file or clip and schedules events by their capture times.

## Frontend state and known limits

The VAL26 patch adds `ObserverReaderState` in
`src/app/services/observer-reader.ts`. `DataModelService` subscribes when the
overlay URL includes a `reader` parameter. It still receives the standard Spectra
data feed, which supplies series configuration, team graphics, and operator
settings. The existing map-ban subscription remains in use. Reader telemetry
then fills the current map's gameplay fields.

The operator panel can override the current map on the relay stream. The panel
keeps its relay running between reader sessions, so a selection applies while no
reader runs. The relay replays the latest selection to new subscribers and keeps
it across reader resets. A `roster` message on the relay's stdin replaces the
roster it sends after each reset. VAL26 applies it to the match's
`map` field, so the current slot and agent-select art can use it. The series
map list, logos, and series score still come from the production feed.

- **Roster mapping.** The local roster lists teams and players in HUD order.
  Health uses those slots. Scoreboard rows can reorder, so each row is joined
  separately from its name text:
  - first by a unique normalized name or alias;
  - otherwise within its board half's team (the majority of that half's name
    matches, else the opposite of the other half, else its side) by the row's
    portrait agent, which must score at least 0.64 and lead the next open
    player by 0.075;
  - otherwise by elimination when one row and one player remain.

  A row matched without its name keeps its stats but not its OCR name, so a
  Korean or unreadable name no longer drops kills, ult or credits. Portrait
  matching needs correct roster agents. The reader caches portraits by a
  16×16 thumbnail and confirms each cache hit against the cached agent, so
  only new portraits pay for a full match. The frontend can match names to
  existing Spectra players, but needs the ordered roster to attach health to
  HUD slots. No automatic Riot roster lookup is implemented.
- **Player cards.** The adapter retains prior values when new OCR cells are
  missing. It rejects impossible ult values. Kills, deaths, and assists skip
  reads the reader flagged for review, and an increase can't exceed five per
  round since the stored value. A lower total is accepted only after three
  agreeing snapshots. Before that rule, one misread (17 read as 47) froze a
  player's kills for the rest of the map.
  Net buy spend is measured from the first readable credit balance in that
  buy phase. Purchases before that read can't be recovered. Weapon and ult
  values become stale when Tab stays closed.
- **Phase.** The Purdue reader samples the top-HUD clock about five times a
  second and confirms matching reads before emitting a change. A clock above
  one minute switches the overlay from buy to combat even with Tab closed.
  A short clock cannot switch active combat back to buy. After a confirmed
  round end, a fresh countdown can start the next buy phase. Scoreboard clock
  samples remain a fallback for the fixed broadcast layout, which has no
  separate clock detector.
  The replay viewer can omit the clock entirely.
- **Rounds and history.** The frontend rejects scoreboard snapshots captured
  before a confirmed round win and ignores repeated or older win events.
  The frontend accepts readable regulation outcomes that fit the score totals
  and recorded side assignments. The Purdue extractor
  reads all 24 regulation positions, with rounds 13 to 24 after the halftime
  divider. A history icon is a few pixels wide, and compression makes the
  kills icon resemble detonated. The Purdue matcher blurs the icon mask
  slightly and only compares reasons possible for the row's side in that
  round, which leaves kills against one alternative at a 0.02 margin. The
  board is translucent, so the Purdue red-icon mask requires r - g above 50
  and r - b above 40. Summit's tan walls (r - g up to 44) filled the looser
  mask and blanked every attacker win. On a
  WebP second-half screenshot it resolved 15 of 16 rounds correctly and left
  one unresolved. The frontend shows the readable outcomes and leaves an
  unresolved slot blank until a later Tab read fills it. The round graph also
  needs a slot for every round it draws, so the overlay pads the record with
  `upcoming` rounds: through 12, through 24 after round 12, and in overtime
  pairs. The current round's slot carries the yellow highlight. The
  overlay colours every past round by each team's current side, as the
  in-game board does, so the whole graph flips at halftime. The current side
  comes from the roster's starting attacker and the round number, with
  overtime alternating every round, because Tab evidence lags until someone
  opens the board after halftime. Each snapshot's history is mapped with the
  sides from its own matched player rows. A board without matched names is
  not used, since a stale side would flip a tied score's history. Each
  `round_won` also appends that round right away, so the graph is current at
  every buy phase without Tab. Its reason is provisional: defused when the
  defenders win after a plant, detonated when the attackers do, and kills
  otherwise. The result appears at its round number even if earlier rounds
  are missing. A later Tab read can fill the gaps and correct the provisional
  reason when it agrees with the HUD winner. Round-win banners evaluate
  `Ace`, `Clutch`, `Team Ace`, and `Flawless` ceremonies from per-round
  `killsThisRound`, `deathsThisRound`, `killedPlayerNames`, and `isAlive`
  state preserved across `roundPhase === "end"` until the next round starts;
  `Thrifty` remains disabled upstream because full loadout totals (including
  abilities and sidearms) are unavailable. Overtime, automatic map reset, and automatic series
  advancement are still unverified or unimplemented.
- **Combat details.** An unambiguously matched victim can be marked dead, and an
  unambiguously matched attacker (restricted to the opposite team when the victim
  is known) records a round kill and victim name.
  Kill-feed OCR adds trailing marks ("Rook *;", "Marlow —") and spaces guild
  tags unevenly, so after an exact match fails the overlay compares letters
  and digits only. It accepts one unique roster player whose name or alias of
  four or more characters appears in the text, or whose name of six or more
  is within two edits. Names the OCR can't read, such as Hangul, still need a
  matching alias.
  End-of-round `isAlive` and per-round K/D state stay frozen after `round_won`
  (allowing a short detector-lag window for the final kill) so post-round deaths
  do not alter `Flawless` or `Clutch`; `hud_alive` transitions track revives to
  preserve `deathsThisRound` and avoid false `Ace` completion. The health bar uses
  the estimated fill without a numeric HP label in reader mode. Per-player
  ability charges aren't collected.

## Validation

Run `python spectra.py test` for the automated suite. It covers relay replay and
live fan-out, the overlay server's routes, caching and path handling, and the
panel's server lifecycle. The panel tests need OpenCV, so run them with the
project `.venv`. The synthetic demo (`python spectra.py demo`) exercises the
browser integration with fictional teams and a 22-second sequence. It checks
data wiring, while private recordings exercise OCR and geometry.

To compare detector output before and after a change, replay the same clip with
the panel's detector flags. Then compare the non-scoreboard events. Scoreboard
snapshots finish asynchronously, so their timing can shift slightly between
runs.

```bash
python spectra.py replay recordings/clip.mp4 --out before.jsonl
python spectra.py replay recordings/clip.mp4 --out after.jsonl
```

The operator panel saves every reader session under
`captures/operator/sessions/<start time>/`. `events.jsonl` is the reader's
stdout, which `reader_relay.py --replay` can serve. `session.log` holds reader
stderr and operator actions with timestamps. `session.json` and `roster.json`
record the command, settings and roster that the session used.

### Calibration cases

The detectors were calibrated on private observer recordings, which aren't
part of this repository. Reproduce these cases with your own clips, and record
the HUD profile, resolution and frame rate of each.

| Case | Result on the calibration clip |
| --- | --- |
| Tab open, then closed | Score remains 2–5. Purdue visibility becomes false at 42.0 s. No new scoreboard captures after Tab closes. |
| Kill feed | Five visible kills, each emitted once. In order the weapon matches were Phantom, Phantom, Odin, Phantom, Bucky. Names were reviewed separately. |
| Plant and round win | One plant at 11.267 s and one round win at 56.550 s, updating 7–9 to 8–9. Those were about 17 ms and 100 ms after the first visible cue in that replay. |
| Health bars | Short red fill around 18.0 s reads as roughly 0.1. Unreadable slots remain `null`. |

A replay file can hold several clips, each tagged with a `clip` field. Use
`reader_relay.py --replay FILE --clip NAME` to serve one of them.

When refining a detector, include controls such as Tab closed, a row staying on
screen, and a HUD hidden by a menu. Check misses, false positives, and duplicate
events separately. For latency, measure the first visible HUD cue against the
event's capture timestamp to compare replays. Measure from capture to the OBS
output frame for the live 500 ms target. The recorded timings exclude OBS and
don't establish live performance.

Useful quick checks from the repository root:

```bash
python reader/live_broadcast_reader.py --help
python reader/extract_broadcast_frame.py --help
python reader/reader_relay.py --help
node --check demo/server.cjs
```

### Updating the VAL26 patch

Build and test in a local fork checkout at
`3f82fd7b013f04ed84c2d20fece83f52ffd2560e`, the `VAL26_COMMIT` in
[`project.py`](../reader/project.py). `python spectra.py setup` creates
`vendor/Spectra-Frontend-VAL26` with the patch applied. Edit the fork there.
Regenerate the patch from bash (Git Bash on Windows): Windows PowerShell's `>`
writes UTF-16, which `git apply` can't read. `.gitattributes` marks `*.patch`
as binary so Git doesn't convert its LF line endings to CRLF on Windows
checkouts, which would also break `git apply`. If the patch creates files, use
`git add -N` for those files so they appear in the diff. Regenerate the patch
only after checking the diff contains the intended changes:

```bash
git -C vendor/Spectra-Frontend-VAL26 diff --check
git -C vendor/Spectra-Frontend-VAL26 diff HEAD > integrations/val26/observer-reader.patch
git -C vendor/Spectra-Frontend-VAL26 apply --reverse --check ../../integrations/val26/observer-reader.patch
python spectra.py setup --skip-python --rebuild
```

The rebuild runs `npm run build` inside the checkout. This revision's lockfile
is out of sync with `package.json`, so setup installs dependencies with
`npm install --package-lock=false`. When the patch in this repository changes,
update an existing checkout with `python spectra.py setup --update-patch`. That
command first saves the checkout's previous diff to
`vendor/Spectra-Frontend-VAL26.before-reset.patch`.

Also run `git apply --check` against a clean checkout at the pinned commit.
Use the demo to verify the board-to-combat-to-buy transition, series branding
during gameplay, and health bars without numeric labels. The demo and the
frontend patch should use compatible reader event shapes.

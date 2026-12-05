# Spectra OCR

Read the visible VALORANT observer HUD and scoreboard, then publish local gameplay
telemetry for Spectra. The optional VAL26 patch combines reader events with
Spectra's team graphics, vetoes, series maps, and series score.

**VAL26 modification notice.** This repository distributes a patch that modifies
Spectra Frontend VAL26 to receive reader events and render approximate HP. See the
fork's [Elastic License 2.0](integrations/val26/LICENSE.md).

| Path | Purpose |
| --- | --- |
| `reader/` | Live reader, still-frame and agent-select extractors, local relay, operator panel, and capture profiles |
| `integrations/val26/` | Patch for the VAL26 frontend fork |
| `demo/` | Mock Spectra server and synthetic gameplay sequence |
| `examples/` | Sample manual roster |
| `deploy/windows/` | Observer-PC launcher and vMix LAN proxy example |

For contributor and agent handoff, see [AGENTS.md](AGENTS.md) and the
[engineering guide](docs/architecture.md).

The original project checkouts, recordings, and generated outputs are local
working files. Put local checkouts under `work/` and captures under `recordings/`
or `captures/`.

## Reader setup

For running the reader on the same Windows PC as VALORANT and rendering in vMix
on a second PC, follow the [Windows and vMix setup](docs/windows-vmix.md),
including the [local operator panel](docs/windows-vmix.md#local-operator-panel).

Python 3, OpenCV, NumPy, and Tesseract are required for OCR. Install Tesseract with
its English language data and shared library separately. On Windows, the live
reader can take an explicit DLL and language-data directory using
`--tesseract-library` and `--tessdata`.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

On PowerShell, activate with `.\.venv\Scripts\Activate.ps1`.

The reader accepts the VAL26 or upstream Spectra frontend's `public/assets`
directory. For spike recognition, supply the `cropped_spike.png` template from
[Live-Valorant-Overlay](https://github.com/deepsidh9/Live-Valorant-Overlay).
These external assets stay in their own checkouts:

```bash
mkdir -p work
git clone https://github.com/nobiiVAL/Spectra-Frontend-VAL26.git work/Spectra-Frontend-VAL26
git clone https://github.com/deepsidh9/Live-Valorant-Overlay.git work/Live-Valorant-Overlay
```

From the repository root, replay an observer recording and save the event stream:

```bash
python reader/live_broadcast_reader.py recordings/observer.mp4 \
  --assets work/Spectra-Frontend-VAL26/public/assets \
  --spike-template work/Live-Valorant-Overlay/app/templates/spike_templates/cropped_spike.png \
  --layout purdue --round-wins --health-bars --kill-names > reader-events.jsonl
```

Use a capture-device index such as `0` in place of the filename for live input.
Use `--events-only` to skip scoreboard OCR. The still-frame extractor is
`reader/extract_broadcast_frame.py` and accepts a still image, `--assets`, and
`--layout`.

## Connect VAL26

The patch was prepared against fork commit
[`3f82fd7`](https://github.com/nobiiVAL/Spectra-Frontend-VAL26/commit/3f82fd7b013f04ed84c2d20fece83f52ffd2560e).
Apply it in a checkout of that commit:

```bash
git -C work/Spectra-Frontend-VAL26 apply --check ../../integrations/val26/observer-reader.patch
git -C work/Spectra-Frontend-VAL26 apply ../../integrations/val26/observer-reader.patch
```

Copy `examples/roster.json` to `roster.local.json` and fill in both teams in HUD
left-to-right order. Each team lists its five players in portrait order and
exactly one team starts on attack. Use unique numeric IDs and Spectra's internal
agent asset keys.

The [agent-select matcher](docs/architecture.md#agent-select-roster-preparation)
can fill agent picks from a calibrated spectator screenshot while preserving the
manually confirmed gameplay HUD order.

To replay the saved events to the frontend:

```bash
python reader/reader_relay.py --replay reader-events.jsonl --roster roster.local.json
```

For live use, pipe the live reader's stdout into the same relay command without
`--replay`. Add `&reader=http%3A%2F%2F127.0.0.1%3A8765%2Fevents` to your usual
VAL26 match-overlay URL. Run the relay where the browser source can reach it.
The relay listens on loopback.

## Local demo

Build the patched fork first. This revision's npm lockfile is out of sync with its
manifest, so install the fork's dependencies without updating its lockfile:

```bash
npm --prefix work/Spectra-Frontend-VAL26 install --package-lock=false
npm --prefix work/Spectra-Frontend-VAL26 run build
npm --prefix demo ci
npm --prefix demo start
```

Open [the local preview](http://127.0.0.1:48765/). Refresh to replay the scripted
buy, combat, spike plant, and round-win sequence. The demo uses fictional teams,
players, and scoreboard data.

To show live reader events with the demo's fictional teams, start the relay
first, then start the demo with `SPECTRA_RELAY_PORT` set to the relay port. The
demo forwards the relay at its own `/events`, so the same overlay URL works:

```powershell
$env:SPECTRA_RELAY_PORT = '8765'
npm --prefix demo start
```

The demo listens on loopback. Every endpoint the page uses is same-origin, so
other devices can open it when you bind it to this PC's LAN address with
`SPECTRA_LAN_IP`. The relay itself stays on loopback:

```powershell
$env:SPECTRA_LAN_IP = '192.168.1.50' # Replace with this PC's LAN IP.
$env:SPECTRA_RELAY_PORT = '8765'
npm --prefix demo start
```

Then open `http://192.168.1.50:48765/overlay?groupCode=DEMO&reader=%2Fevents`
from this PC or another device on the network. The demo answers only on that
address, so `127.0.0.1` stops working until you clear `SPECTRA_LAN_IP`. Allow
inbound TCP 48765 in Windows Firewall for that network only, because anyone who
can reach the port can view the overlay and its event stream. The overlay
reconnects to the event stream after a relay restart.

You can also publish the loopback demo through an HTTPS tunnel that runs on this
PC, such as `ngrok http 48765`. Use the tunnel's address with the same path.

## Current coverage

Scoreboard layouts and the top HUD are calibrated to recorded observer frames.
The reader has replay coverage for guns, ult charge, current credits, K/D/A,
kills, spike plants, round wins, and approximate HP. It uses a manual roster.
Buy/combat inference, roster matching, and round-history coverage still need
full-map live validation. The separately sourced spike template remains under
[Live-Valorant-Overlay's MIT license](https://github.com/deepsidh9/Live-Valorant-Overlay/blob/main/LICENSE).

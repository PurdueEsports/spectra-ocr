# Spectra OCR

Spectra OCR reads the VALORANT observer HUD and scoreboard from the screen and
sends the live gameplay data to a patched Spectra VAL26 overlay in vMix. Spectra
still supplies team graphics, vetoes, series maps and the series score. The
reader adds round state, kills, deaths, spike plants and the spike carrier,
round wins, round ceremonies, and the round graph, approximate HP, guns, shields, ult charge,
credits and K/D/A.

**VAL26 modification notice.** This repository distributes a patch that modifies
Spectra Frontend VAL26 so it can receive reader events and show approximate HP.
See the fork's [Elastic License 2.0](integrations/val26/LICENSE.md).

## Quick start (Windows observer PC)

You need these:

- 64-bit Python 3.12 or newer
- Git
- Node.js LTS
- 64-bit Tesseract, with English `eng.traineddata` and its DLL

Install Python first, then run this from the repository root in PowerShell:

```powershell
python spectra.py setup
```

Setup offers to install any of the other three that are missing with winget.
Pass `--yes` to install them without asking.

Setup does the following:

- creates `.venv`;
- installs the Python requirements, including DXcam;
- clones VAL26 at the pinned commit and applies the
  [observer-reader patch](integrations/val26/observer-reader.patch);
- builds the overlay;
- creates `roster.local.json` from the [example](examples/roster.json).

You can rerun setup at any time. It skips work that is already done.

To start a show, double-click **Start Spectra OCR.cmd**, or run
`.venv\Scripts\python.exe spectra.py start`. The operator panel opens at
http://127.0.0.1:8766/. Other PCs on the network can open it too, at the address
the console prints. They can operate the reader, but paths and server settings
can only be changed on the reader PC. From there you can:

- set up capture and Tesseract;
- prepare the roster from an agent-select screenshot, or mid-map from the Tab
  board and top bar;
- start and stop the reader for each map;
- copy the vMix browser input URLs.

The [show-day guide](docs/windows-vmix.md) covers the full Windows and vMix
setup.

## Launcher commands

Run each command as `python spectra.py COMMAND`. Once setup has finished, any
Python works; commands that need OpenCV use `.venv` automatically.

| Command | What it does |
| --- | --- |
| `setup [--postgame]` | Installs or updates everything. `--postgame` adds the post-game graphic dependencies and generator, and `--update-patch` replaces an older patch in the VAL26 checkout. |
| `start` | Opens the operator panel. The panel runs the reader, the relay and the vMix overlay server. |
| `doctor` | Checks this PC's setup without starting anything. |
| `demo [--relay-port 8765]` | Previews the overlay at http://127.0.0.1:48765/ with a scripted mock match, or with a running relay. |
| `replay VIDEO --out events.jsonl` | Runs the reader with the panel's detectors on a recording. Other flags pass through to the reader. |
| `test` | Runs the automated tests. |

## How it fits together

```mermaid
flowchart LR
    game["VALORANT observer display"] --> reader["Reader (subprocess)"]
    subgraph panel["Operator panel process"]
        feed["Event feed"]
        relay["Relay :8765"]
        overlay["Overlay server :8080"]
        ui["Panel UI :8766"]
    end
    reader -- "NDJSON on stdout" --> feed
    feed --> relay
    feed --> overlay
    overlay -- "overlay, /events, /postgame" --> vmix["vMix browser input"]
    spectra["Spectra services"] --> vmix
```

The panel serves the built overlay, the reader's event stream and the post-game
page from a single LAN port, so vMix needs no separate web server. The relay
port carries the same stream for `curl`, the demo and post-game lookups. The
[engineering guide](docs/architecture.md) covers the event contract and the
detectors.

| Path | Purpose |
| --- | --- |
| `spectra.py` | Launcher for setup, the panel, the demo, replays and tests |
| `reader/` | Reader, operator panel, relay, overlay server, post-game page and renderer, and still-frame and agent-select tools |
| `reader/project.py` | Shared default paths, ports and the pinned VAL26 commit |
| `integrations/val26/` | Patch for the VAL26 frontend fork |
| `demo/` | Mock Spectra server with synthetic events |
| `examples/` | Sample roster |
| `tests/` | Detector, relay, overlay server, panel and project tests |
| `docs/` | [Show-day guide](docs/windows-vmix.md), [engineering guide](docs/architecture.md) and [roadmap](docs/roadmap.md) |

Local files stay out of Git:

- `.venv/`;
- `roster.local.json`;
- recordings under `recordings/`;
- panel settings and graphics under `captures/`;
- the VAL26 and post-game checkouts that setup clones into `vendor/`.

## Development on Linux or macOS

Live capture needs Windows, but everything else runs elsewhere. Install
Tesseract (for example, `tesseract-ocr` on Debian or Ubuntu), then run:

```bash
python3 spectra.py setup
python3 spectra.py test
python3 spectra.py replay recordings/observer.mp4 --out reader-events.jsonl
python3 reader/reader_relay.py --replay reader-events.jsonl --roster roster.local.json
```

To watch a replay in the overlay:

1. Run the relay command in one terminal.
2. Run `python3 spectra.py demo --relay-port 8765` in another.
3. Open http://127.0.0.1:48765/overlay?groupCode=DEMO&reader=%2Fevents.

The demo uses fictional teams and players. It listens on every interface, so
other devices can open it at this PC's address. Set `SPECTRA_LAN_IP` to listen
on one address only.

The panel also runs off Windows. Enter a path in **Replay video** to process a
recording instead of capturing the desktop.

Manual patch and npm steps, the event contract, and the calibration cases are in
the [engineering guide](docs/architecture.md).

## Current coverage

Scoreboard layouts and the top HUD are calibrated to recorded observer frames at
1920×1080. Replays cover:

- guns, ult charge, credits and K/D/A;
- kills, spike plants and round wins;
- approximate HP.

Partial HP, shields, the spike carrier and top-bar deaths are calibrated on
screenshots only and still need a replay check.

The roster is entered by hand, or filled from an agent-select or in-game Tab
screenshot. Tab rows whose names OCR can't read, such as Korean names, are
placed by their portrait agent. The kill feed can't read those names either,
so their deaths come from the top-bar portraits.
Buy/combat inference, roster matching and round history still need validation
over a full live map. Open items are in the [roadmap](docs/roadmap.md).

The spike template in `reader/templates/spike.png` comes from
[Live-Valorant-Overlay](https://github.com/deepsidh9/Live-Valorant-Overlay) and is
used under its [MIT license](reader/templates/spike.LICENSE).

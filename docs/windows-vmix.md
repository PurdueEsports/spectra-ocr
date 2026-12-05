# Windows observer PC and vMix

Run VALORANT and the OCR reader in the same signed-in Windows desktop session.
The reader takes frames from the display through DXcam's Desktop Duplication
backend. vMix runs on the other machine and composites the web overlay over its
existing gameplay input.

## Prepare the Windows observer PC

1. Install 64-bit CPython 3.12 or 3.13, PowerShell 7.4+, and a 64-bit Tesseract
   installation with an English `eng.traineddata` file and a shared DLL. The
   script takes the actual DLL and `tessdata` directory paths on that machine.
2. From the repository root, install the Python dependencies and prepare the
   patched VAL26 frontend using the [README](../README.md). The Windows
   requirement installs DXcam automatically. Keep the built frontend on this
   PC if it will serve the vMix browser.
3. Copy `examples/roster.json` to `roster.local.json`, then enter the tournament
   roster in HUD order. The launcher expects this file unless given `-Roster`.
   For known teams, you can use a
   [locked agent-select screenshot](architecture.md#agent-select-roster-preparation)
   to fill agent picks before starting the map.
4. Put the observer view on the selected 16:9 display. Start with borderless
   fullscreen and a 1920×1080 observer HUD. The reader supports coordinates
   scaled to 2560×1440, which still needs a live calibration check. Stay in the
   signed-in desktop session so the reader sees the game during production.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe reader\live_broadcast_reader.py --list-displays
.\.venv\Scripts\python.exe reader\live_broadcast_reader.py --desktop 0 --check-capture
```

Use the reported DXcam device/output indexes for multiple monitors or GPUs.
`--check-capture` acquires a frame and reports its dimensions. It cannot confirm
that the selected display is showing VALORANT. To test that, open Tab in an
observer match and verify that the roster and score appear in the overlay.

## Local operator panel

From the repository root, start the operator panel on the reader PC:

```powershell
.\.venv\Scripts\python.exe reader\operator_panel.py
```

Open `http://127.0.0.1:8766/` on that PC. Fill in **Reader settings**, save, then
use **Check setup**. **Capture display in 3 s** gives you time to switch to the
locked agent-select screen. Alternatively, load a PNG or JPEG screenshot. The
preview, OCR candidates, and portrait scores stay on the reader PC. Review the
ten player/agent selections and save the roster for the next start. This
preserves your existing gameplay HUD slot order.

The panel starts the relay when it opens and keeps it running until the panel
closes, so the overlay stays connected between matches. Use **Start reader**
and **Stop** to control the reader. Stopping the reader holds the last score,
player stats, and round history on the overlay. **Start reader** resumes that
state with the saved roster when the map and HUD roster slots still match.
Choose **Start new map** to clear gameplay state, including when two maps in
a row use the same map name. A different map, different players or HUD slot
order, or replay video also starts with a clean state. A relay port change takes effect at the next
reader start or map change while the reader is stopped. The panel shows score, Tab visibility, event counts, and recent logs. Enter a
local path in **Replay video** to test without Windows desktop capture. It
processes as quickly as the reader can. Clear the path before the show.

Use **Current map** to replace the overlay's live map label and agent-select
map art. Choose a map and click **Apply map**. The panel sends the change
immediately, including between matches while the reader is stopped, and keeps it
for later panel sessions.
Set this for each map, or choose **Use Spectra map** to clear the override.
Past and future maps, vetoes, and the series score still come from Spectra.
The overlay URL needs the usual `reader` parameter.

The operator panel listens on loopback. Keep using the existing LAN overlay URL
in vMix. The vMix proxy serves the overlay and the relay stream. The panel holds
its relay port for as long as it is open, so use either the panel or the
PowerShell launcher below for a given relay port. Stop live capture before
capturing the desktop from the panel. Screenshot upload remains available
during a reader session. Reviewed rosters take effect on the next start.

## Start OCR and the relay

In PowerShell 7.4+, run the launcher with the installed Tesseract paths. These
examples use a common installation location. Replace the names if your
distribution uses a different DLL.

```powershell
.\deploy\windows\start-reader.ps1 `
  -Adapter 0 -Display 0 -CaptureFps 60 `
  -TesseractLibrary "C:\Program Files\Tesseract-OCR\libtesseract-5.dll" `
  -Tessdata "C:\Program Files\Tesseract-OCR\tessdata"
```

The launcher enables round wins, approximate HP, and kill-victim OCR. It pipes
UTF-8 JSONL into the relay, which listens on `127.0.0.1:8765` and exits when the
reader closes the pipe. `-Python`, `-Roster`, `-Assets`, and `-SpikeTemplate`
override the default project paths. Ctrl+C stops the pipeline. If 60 FPS causes
contention on the observer PC, test a lower `-CaptureFps` and recheck event timing.

On the reader PC, check the raw event connection in a separate terminal:

```powershell
curl.exe -N http://127.0.0.1:8765/events
```

You should receive a reset and roster at connection time. Open Tab to see
scoreboard snapshots. The observer feed also produces kill, spike, and round-win
events with Tab closed. The Purdue reader also samples the top-HUD clock with
Tab closed, so the patched overlay can switch from buy to combat independently.

## Serve VAL26 to the vMix PC

The provided [Caddyfile](../deploy/windows/Caddyfile) serves the built Angular
overlay and proxies `/events` to the loopback relay. Caddy streams SSE responses
as they arrive. The sample listens on loopback by default.

Before launching, set `SPECTRA_LAN_IP` to the reader PC's production LAN address.
Make sure TCP 8080 is reachable from the vMix PC under the venue's firewall rules.
The example uses HTTP on the production LAN. For an existing HTTPS deployment,
use its trusted certificate and proxy the event stream under the same origin as
VAL26. Leave the internal relay on loopback.

Configure `assets/config/config.json` in the built frontend directory with
Spectra's actual `serverEndpoint` and `mapbanEndpoint`. These must be reachable
from the **vMix** PC because the browser opens those connections. If the group
and series configuration already comes from Spectra, keep using the usual group
code and map-ban session. The proxy in this repo serves the overlay and reader
events. Spectra's services have their own endpoints.

```powershell
$env:SPECTRA_LAN_IP = '192.168.1.50' # Replace with the reader PC's LAN IP.
caddy run --config deploy\windows\Caddyfile --adapter caddyfile
```

Set `SPECTRA_FRONTEND_DIST` if the built browser directory is elsewhere.
If you chose a different `-RelayPort`, set `SPECTRA_RELAY_PORT` to the same port.

On the vMix PC, first load this URL in a regular browser to check data and
reachability, then add it under **Add Input → Web Browser**. Replace the example
IP and group code:

```text
http://192.168.1.50:8080/overlay?groupCode=YOUR_GROUP&reader=%2Fevents
```

Set the browser input to the production canvas size, for example 1920×1080, and
place it over the gameplay input using vMix's overlay controls. The canvas size
can differ from the game display's capture size.

## Post-game stat graphics

The operator panel can generate a PNG automatically after each live map. It
uses the local [val-image-generator](https://github.com/ranamerp/val-image-generator)
checkout's renderer, artwork, and `colors.json`. If needed, install its rendering
dependencies into an ignored directory from the Spectra OCR root:

```powershell
.\.venv\Scripts\python.exe -m pip install --target work/postgame-deps Pillow requests
```

Use the active map's roster. A player whose roster name omits the tag can
include an optional `"riotId": "Name#Tag"`. One tagged player is sufficient
for the API lookup. All ten accounts must still match the roster by name,
alias, or Riot ID. Optionally set each team's `name` in the roster for the
graphic. Otherwise the generator uses `team_a` for the starting attackers and
`team_b` for the starting defenders from `colors.json`.

The panel uses the API key from the generator's local `main.py`. You can
override it with `HENRIK_API_KEY` in the environment that starts the panel.

```powershell
.\.venv\Scripts\python.exe reader/operator_panel.py
```

In **Reader settings**, enable **Generate a graphic after each live map** and
save. If the roster has no tagged player, enter the first player's tag
(for example, `#0000`) in **Post-game Riot tag**. A full `Name#Tag` selects
a specific lookup player. Set **Spectra group code** to the group in the
match overlay URL to pull both team names when the graphic renders.
Choose
the map in **Current map** and click **Apply map**, then start the reader.
The graphic uses the roster loaded at reader start and the selected map when
the final score arrives. A background job waits up to five minutes for a new
custom match with matching players and score. It saves one PNG per match ID in
`captures/postgame/` and shows a download link in **Diagnostics**. The job
continues if you stop the reader between maps. Keep the operator panel open
until it finishes. Replay sessions skip automatic generation.

Add `http://READER-PC:8080/postgame` as a **Web Browser** input in vMix, using
the same host as the match overlay. Set it to 1920×1080. The page stays
transparent until a graphic is available and checks for a new image every two
seconds. For the PNG alone, use `http://READER-PC:8080/postgame/latest.png`.
Both routes are on the existing Caddy server.

For a manual render, set `PYTHONPATH` to the resolved `work/postgame-deps`
directory and run `reader/postgame_graphic.py` with `--match-id UUID` or
`--match-json PATH` (a saved HenrikDev v4 response). Use `--roster` to point
the command to the roster used in that map.

To edit a rendered player name, add `"graphicName": "Preferred spelling"`
to that player in the roster. The graphic still matches the player's
original name, aliases, or Riot ID. Windows renders Hangul player names
using Malgun Gothic when it is available. To redraw an existing graphic,
add `--replace`. The new PNG also becomes the image served to vMix.
Use `--spectra-group GROUP` to get the team names in HUD order from the
configured Spectra match server for a manual render.

## Rehearsal checks

- From the vMix PC, load the overlay and its `/events` stream. Verify the
  Spectra team names and series data arrive alongside OCR updates.
- On a live observer match, verify Tab OCR, then close Tab and check kills,
  plants, and round wins over several rounds. If program shares that observer
  feed, opening Tab is visible on program unless production cuts away.
- Watch the composed program output for timing. Compare each visible kill,
  plant, and round win with its overlay update and check the less-than-500 ms
  target under match load.
- Refresh the browser input and restart the reader between maps with the next
  roster. Verify what the overlay displays while the feed reconnects.

References: [DXcam display capture](https://github.com/ra1nty/DXcam),
[PowerShell native-command redirection](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_redirection),
[Caddy reverse proxy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy),
and [vMix Web Browser input](https://www.vmix.com/help28/WebBrowser.html).

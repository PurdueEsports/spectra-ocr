# Show-day guide: Windows observer PC and vMix

VALORANT, the reader and the operator panel all run on the Windows observer PC,
in the same signed-in desktop session. The reader captures the display through
DXcam's Desktop Duplication backend. vMix runs on another machine. It loads the
overlay from the panel as a Web Browser input and composites it over the
gameplay input it already has.

## One-time setup

1. Install the following:
   - 64-bit CPython 3.12 or 3.13;
   - Git for Windows;
   - Node.js LTS;
   - 64-bit Tesseract with the English `eng.traineddata` and its shared DLL.
2. From the repository root, run:

   ```powershell
   py -3.12 spectra.py setup
   ```

   Add `--postgame` if you'll render post-game graphics. If Git, Node.js or
   Tesseract is missing, setup offers to install it with winget (`--yes`
   accepts without asking).

   Setup creates `.venv` and installs the requirements, including DXcam. It also
   builds the patched VAL26 overlay into
   `vendor/Spectra-Frontend-VAL26/dist/spectra-frontend/browser`. Rerun setup
   after pulling changes. It rebuilds the overlay only when the patch changed.

3. Edit `assets/config/config.json` in that built directory. Set Spectra's real
   `serverEndpoint` and `mapbanEndpoint`. These must be reachable from the
   **vMix** PC, because the browser makes those connections. Setup keeps your
   edited config when it rebuilds.
4. Allow inbound TCP 8080 in Windows Firewall, on the production network only.
   Anyone who can reach the port can view the overlay and its event stream.
   The panel (8766) and relay (8765) also listen on every interface. Open them
   only if another PC needs them. Anyone who can reach 8766 can run the reader
   and change general settings, but paths, ports and the LAN IP can only be
   changed on this PC. Windows may ask to allow Python through the firewall
   the first time the panel starts.
5. Find the capture display:

   ```powershell
   .\.venv\Scripts\python.exe reader\live_broadcast_reader.py --list-displays
   .\.venv\Scripts\python.exe reader\live_broadcast_reader.py --desktop 0 --check-capture
   ```

   Note the DXcam adapter and display indexes. `--check-capture` only confirms
   that a frame arrives. Check that it shows VALORANT later, with Tab open in an
   observer match.

6. Run `.venv\Scripts\python.exe spectra.py doctor`. Every line should read
   `[ok]` except settings you haven't filled in yet.

Put the observer view on the selected 16:9 display. Use borderless fullscreen
with a 1920×1080 observer HUD. Coordinates scale to 2560×1440, but that hasn't
had a live calibration check yet.

## Start the panel

Double-click **Start Spectra OCR.cmd**, or run:

```powershell
.\.venv\Scripts\python.exe spectra.py start
```

The panel opens at http://127.0.0.1:8766/ and keeps running until you close the
console window. Other PCs can open it at this PC's LAN address, which the
console prints. While it's open, it also runs two servers:

- the relay, on port 8765;
- the vMix overlay server, on port 8080.

All three listen on every network interface.

The relay keeps running between maps, so the overlay stays connected.

In **Reader settings**:

1. Check the Tesseract paths, the adapter and display indexes, and the capture
   FPS.
2. Under **Overlay server for vMix**, you can enter this PC's production LAN IP
   to serve only that network. Leave it blank to serve every interface, or
   enter `127.0.0.1` to serve this PC only.
3. Optionally, enter the **Spectra group code** so the vMix links include it.
4. Click **Save settings**, then **Check setup**.

**vMix browser inputs** lists the URLs to copy:

| Input | URL |
| --- | --- |
| Match overlay | `http://LAN-IP:8080/overlay?groupCode=YOUR_GROUP&reader=%2Fevents` |
| Post-game graphic | `http://LAN-IP:8080/postgame` |

On the vMix PC:

1. Open the match overlay URL in a regular browser to check reachability and
   data.
2. Add it under **Add Input → Web Browser** at the production canvas size, for
   example 1920×1080. The canvas size can differ from the game capture size.
3. Place it over the gameplay input with vMix's overlay controls.

The panel also shows how many browsers are connected.

## Each map

1. **Roster.** At locked agent select, click **Capture display in 3 s** and
   switch to the game. You can also use **Load screenshot**. Review the ten
   player and agent choices, then click **Save reviewed roster**. This keeps the
   gameplay HUD slot order already in the roster. The preview, OCR candidates
   and portrait scores stay on this PC. You can also edit `roster.local.json` by
   hand:
   - list both teams in HUD left-to-right order;
   - list each team's five players in portrait order;
   - mark exactly one team as starting on attack;
   - use unique numeric IDs and Spectra's agent asset keys;
   - add known OCR misreads as aliases. Tab rows match by name or alias first;
     a row whose name can't be read (a Korean name, for example) falls back
     to its portrait agent or elimination, so agents must be correct.

   If agent select was missed, set **Screen** to **In game**. Hold Tab in the
   game and capture with the reader stopped, or load a screenshot while it
   runs. The review lists the ten HUD slots with the agents from the top bar
   and the names from the Tab board. Check the names, the team on the left and
   the left team's starting side, then save.
2. **Current map.** Choose the map and click **Apply map**. The overlay updates
   immediately, even while the reader is stopped, and the choice is saved for
   later sessions. **Use Spectra map** clears the override. Spectra still
   supplies past and future maps, vetoes and the series score.
3. **Start reader** for the first map. For later maps, use **Start new map**,
   which clears the score, stats and round history. This includes back-to-back
   maps with the same name.
4. **Stop** holds the last score, stats and history on the overlay. **Start
   reader** resumes them if the map and HUD roster slots still match. A
   different map, roster, slot order or replay video always starts clean.

Stop the reader before capturing the desktop from the panel. Screenshot upload
works at any time. A roster saved from agent select takes effect at the next
start. An in-game roster reaches the overlay immediately, and the reader keeps
the current map's score and history.

The panel shows the score, Tab visibility, event counts and **Reader logs**. If
**Replay video** has a path in it, the panel processes that file as fast as it
can instead of capturing the desktop. Clear it before the show.

To watch the raw event stream on the reader PC, run:

```powershell
curl.exe -N http://127.0.0.1:8765/events
```

You should get a reset and the roster as soon as you connect. With Tab closed,
you still get kills, spike plants, round wins and top-HUD clock samples. Open
Tab to add scoreboard snapshots.

## Post-game stat graphics

The panel can render a PNG after each live map. Rendering uses the
renderer, artwork and `colors.json` from
[val-image-generator](https://github.com/ranamerp/val-image-generator).

1. Run `py -3.12 spectra.py setup --postgame` once. This installs Pillow and
   requests into `.venv` and clones the generator into `vendor/`.
2. In **Reader settings**, enable **Generate a graphic after each live map**.
   **Post-game generator checkout** already points at the cloned generator.
3. If the roster has no tagged player, enter one player's tag (for example,
   `#0000`) in **Post-game Riot tag**. A full `Name#Tag` picks a specific
   player for the lookup.
4. Set **Spectra group code** so the graphic shows both team names.

The API key comes from the generator's `main.py`. To use your own, set
`HENRIK_API_KEY` before you start the panel.

Roster requirements:

- All ten accounts must match the roster by name, alias or Riot ID.
- Players can carry an optional `"riotId": "Name#Tag"`.
- A `"graphicName"` changes the name drawn on the graphic.
- Each team can have an optional `name` for the graphic. Without one, the
  generator uses `team_a` for the starting attackers and `team_b` for the
  starting defenders from `colors.json`.

When the final score arrives, a background job waits up to five minutes for a
custom match with the same players and score. It uses the roster loaded at
reader start and the map selected at that point. The job saves one PNG per
match in `captures/postgame/` and links it under **Diagnostics**. Keep the panel
open until the job finishes, even after you stop the reader. Replay sessions
skip automatic generation.

The `/postgame` vMix input stays transparent until a graphic exists. It checks
for a new image every two seconds. `/postgame/latest.png` serves the image on
its own.

For a manual render, run `reader/postgame_graphic.py` with either
`--match-id UUID` or `--match-json PATH`, and point `--roster` at that map's
roster. Two more options are available:

- `--spectra-group GROUP` uses the group's team names;
- `--replace` redraws an existing graphic and makes it the one vMix shows.

Windows renders Hangul names with Malgun Gothic when that font is available.

## Rehearsal checks

- Load the overlay and `/events` from the vMix PC. Check that Spectra team
  names and series data arrive alongside the OCR updates.
- In a live observer match, check Tab OCR. Then close Tab and check kills,
  plants and round wins over several rounds. If program shares the observer
  feed, opening Tab shows on program unless production cuts away.
- Watch the program output for timing. Compare each kill, plant and round win
  with its overlay update, against the under-500 ms target under match load.
- Between maps, refresh the browser input and start the next map with its
  roster. Check what the overlay shows while it reconnects.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Port 8766, 8765 or 8080 is already in use | Another panel or web server is running. Close it, or change the port in **Reader settings** (`spectra.py start --port` changes the panel port). |
| `npm is not on PATH` during setup | Open a new terminal after installing Node.js. With fnm, run `fnm env --use-on-cd \| Out-String \| Invoke-Expression` first. |
| Setup reports an older patch | Run `spectra.py setup --update-patch`. Setup saves the old diff next to the checkout before replacing it. |
| The overlay loads but shows no Spectra data | Check `serverEndpoint` and `mapbanEndpoint` in the built `config.json`, as seen from the vMix PC. |
| A black frame or the wrong screen | Rerun `--list-displays` and fix the adapter and display indexes. |
| Two `python.exe` processes per reader | This is expected: the venv launcher starts the real interpreter as a child process. |
| Lowering capture FPS | If 60 FPS causes contention, lower **Capture FPS** in **Reader settings** and recheck event timing. |

References: [DXcam](https://github.com/ra1nty/DXcam)
and [vMix Web Browser input](https://www.vmix.com/help28/WebBrowser.html).

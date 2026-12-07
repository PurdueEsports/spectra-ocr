# Roadmap

This is the open work after the first live use. "Critical", "Non-critical" and
"Aesthetic" are the operator's priority labels. Items without a label haven't
been prioritised yet.

## Verify on a live observer feed

- [ ] A later Tab read corrects a provisional round reason.
- [ ] Buy-to-combat and round-end-to-buy transitions work with Tab closed. The
  recorded replay viewer can omit the round clock, so replays can't show this.
- [ ] The round-history graph's colours flip on their own at the round-13 side
  swap. Check `startsAttacking` in the roster first. An earlier live map
  resolved every attacker win and matched the Tab board through round 16, but
  side detection and history storage have changed since then.
- [ ] Stopping and starting the reader mid-map keeps the score, stats and
  history, and **Start new map** clears them.
- [x] **Critical:** every killed player greys out, on both sides. The operator
  confirmed this live after the top-bar death detector was added, including
  red-side deaths after the switch that the kill feed couldn't name.
- [ ] Replay the top-bar death detector, partial HP, shields and the spike
  carrier on a positive clip and a control clip. They were calibrated on
  screenshots only.
- [ ] The K/D/A guards hold over a full map, with no stuck or rejected values.
- [ ] The Tab detector cutoff (lowered from 0.38 to 0.25) and the credits-symbol
  masking hold up. Both were tested on one compressed screenshot and still
  controls only. Replay a positive clip and a control clip.
- [ ] The Windows-only parts of the launcher work, which were developed off
  Windows:
  - DXcam capture from the panel;
  - the `Start Spectra OCR.cmd` wrapper;
  - LAN binding and port-conflict detection on the overlay server;
  - `spectra.py setup` building the overlay with the system's npm.

## Open implementation work

1. Reject junk Tab snapshots in the reader before the relay caches them,
   especially during Tab close and timeout overlays. Investigate snapshots
   whose history has fewer entries than the confirmed score total. The overlay
   currently rejects those histories entirely.
2. Emit kill-feed rows even when no weapon icon matches, so ability kills grey
   players out as soon as the feed shows them. The top-bar portraits already
   catch these deaths about 0.6 s later. Check a control recording for false
   kills.
3. **Critical (may no longer be needed):** add an operator panel button, rather
   than an overlay control, to refresh round outcomes. Instant outcomes and
   gap-tolerant history may already cover this. Ask the operator before
   building or dropping it.
4. **Non-critical:** Korean OCR for victim and Tab names. A trial on one
   1024×575 Tab screenshot read 프란조스 as 포란로스 with `kor+eng`; `eng` reads
   it as "Reed". English names stayed correct with `kor+eng` but broke with
   `kor` alone, and `kor+eng` took twice as long as `eng`. To do:
   - have `spectra.py setup` download `kor.traineddata` (tessdata_fast, 1.7 MB)
     into the `tessdata` setting's folder, since the winget install ships only
     `eng`;
   - run a `kor+eng` pass only on name crops whose `eng` reading matches no
     roster player;
   - compare Hangul names by jamo (NFD) rather than syllable. Against
     프란조스, 포란로스 scores 0.78 instead of 0.50;
   - stop `hud_roster.consensus` from dropping readings under three
     characters, which loses two-syllable names;
   - recheck on a native 1080p or 1440p capture, and use the same matching for
     live Tab stats.

   Stored name crops are an alternative to OCR. Tab stats no longer depend on
   this: rows with unreadable names are matched by portrait agent or
   elimination, so Korean OCR only affects the displayed name text.
5. Team names and logo URLs as a roster fallback when the Spectra feed has no
   match data.
6. **Non-critical:** detect timeouts directly, for a better provisional reason.
7. End the round from a Tab snapshot's score when no `round_won` arrives.
   `hud_score` already corrects the score after a restart or jump, but it
   doesn't help when the top-HUD digits can't be read at all.
8. **Non-critical:** better HP extraction, including full-health flicker and
   Sage heal colours.
9. **Non-critical:** manual data overrides and a buy menu preview in the
   operator panel. The panel is served on the LAN, but path and server settings
   can only be changed from the reader PC.
10. **Aesthetic:** path-validity indicators beside the panel's Tesseract
    settings.
11. **Non-critical:** a manual round-state override in the panel for when
    automatic detection misses or misreads a transition.
12. A panel button to sync players' selected agents at the start of a new match.

Before each map, put real gamertags and known OCR misreads (as aliases) in the
roster, with correct agents. Tab rows match by exact normalized name or alias
first, then by portrait agent within the team, then by elimination.

## Post-game graphics

- [ ] Verify automatic generation after a live map. So far, only manual
  generation and delivery to vMix have been tested live. Fix the team-name order
  first.
- [ ] Fix swapped team names. `render` in `reader/postgame_graphic.py` pairs
  Spectra's two team names with the roster's teams by position. Spectra can list
  the teams in a different order from the roster, which swaps the names. Redraw
  affected graphics afterwards with that map's roster and `--replace`.
- [ ] Confirm which extra stats the end-of-match summary needs. Candidates
  include per-player assists, first bloods, plants and defuses.

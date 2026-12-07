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
- [ ] **Critical:** every killed player greys out, on both sides. Check a full
  round against the kill feed, including an ability kill and a Classic kill.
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
2. Emit kill-feed rows even when no weapon icon matches, so ability kills can
   grey players out. Check a control recording for false kills. This is part of
   the Critical greying item.
3. **Critical (may no longer be needed):** add an operator panel button, rather
   than an overlay control, to refresh round outcomes. Instant outcomes and
   gap-tolerant history may already cover this. Ask the operator before
   building or dropping it.
4. **Non-critical:** Korean OCR for victim and Tab names. Try `kor+eng` for name
   fields, or compare against stored name crops.
5. Team names and logo URLs as a roster fallback when the Spectra feed has no
   match data.
6. **Non-critical:** detect timeouts directly, for a better provisional reason.
7. End the round from a Tab snapshot's score when no `round_won` arrives.
   `hud_score` already corrects the score after a restart or jump, but it
   doesn't help when the top-HUD digits can't be read at all.
8. **Non-critical:** better HP extraction, including full-health flicker and
   Sage heal colours.
9. **Non-critical:** manual data overrides and a buy menu preview in the
   operator panel. The panel UI itself is still loopback only. The vMix overlay
   is already served on the LAN.
10. **Aesthetic:** path-validity indicators beside the panel's Tesseract
    settings.
11. **Non-critical:** a manual round-state override in the panel for when
    automatic detection misses or misreads a transition.
12. A panel button to sync players' selected agents at the start of a new match.

Before each map, put real gamertags and known OCR misreads (as aliases) in the
roster. Tab rows need an exact normalized name or alias match.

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

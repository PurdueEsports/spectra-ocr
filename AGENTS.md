# Working on Spectra OCR

Start with [the README](README.md) for setup and the `spectra.py` launcher, and
[the engineering guide](docs/architecture.md) for the data flow, event contract,
and replay checks. The reader works from observer pixels. Spectra still supplies
production configuration such as team graphics and series state. Open work is
in [the roadmap](docs/roadmap.md).

## Where to edit

- Change frame geometry, OCR, or icon matching in `reader/`.
- Change transport behavior in `reader/reader_relay.py`. Keep stdout from the
  reader valid newline-delimited JSON and send diagnostics to stderr. The
  operator panel runs the relay in-process, and `reader/overlay_server.py`
  serves the same feed to vMix. Check both when changing stream behavior.
- Change default paths, ports and the pinned VAL26 commit in
  `reader/project.py`, not in each script. Setup and maintenance steps belong in
  `spectra.py`.
- Change frontend behavior in a local checkout of the pinned VAL26 revision and
  regenerate `integrations/val26/observer-reader.patch` from bash. The checkout
  under `vendor/` is ignored by Git, so changes there alone won't ship.
- Use `demo/` to exercise the frontend with synthetic events. Put private
  recordings, local rosters, generated replays, and cloned dependencies in
  ignored locations.

## Working conventions

- Preserve capture timestamps through the reader and relay. Scoreboard reads
  finish asynchronously and may arrive after a newer round-win event.
- Treat low-confidence or missing data as unknown. A missing HP bar doesn't
  imply death, and an unresolved kill-feed name doesn't identify a player.
- Keep HUD left/right slots, scoreboard attack/defense rows, and stable roster
  IDs distinct when matching players or teams.
- For detector changes, replay both a positive clip and a control clip with
  `python spectra.py replay`. Check duplicate events, event timestamps, and what
  happens at buy-phase transitions. Run `python spectra.py test` after relay,
  overlay server, panel or launcher changes.
  For VAL26 changes, verify the patch against the pinned base, build the fork,
  and run the mock demo. The [engineering guide](docs/architecture.md#validation)
  lists the calibration cases and what they cover.

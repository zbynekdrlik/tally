# tally — the camera tally lights

tally develops the camera tally lights of the AV rig: the ESP8266 / ESP32-S3 firmware (`tally/esp/`),
the strih relay + OBS client `strih-tally` (`scripts/strih_tally.py`, `scripts/strih_tally_decision.py`)
and the per-cambox USB bridge `cambox-tally` (`scripts/cambox_tally.py`), with their systemd units.
Imported from camera-box with history (tally#3, camera-box#1599, owner 14.12.2026).

## Ownership

- **tally** develops and RELEASES: every merge to `main` publishes `vX.Y.Z` (from `VERSION`) with the
  firmware dir tarball, the three images, the service tarball and `SHA256SUMS` (`scripts/package-release.sh`).
- **camera-box** installs a PINNED tally release on the rig (setup-strih 16f / verify-strih 42,
  `cambox-tally-deploy.sh`, `tally-firmware.sh`, `tally-creds-exec.sh`). A change to release file names,
  install paths or a unit's command line is a contract change: ticket in camera-box.
- **dcontroller** owns the rig layouts and shows the lamps (`GET /api/status` on :9240, dcontroller#202).

## Branches + version

- `main` + `dev` only. Work on `dev`, PR dev -> main (merge commits).
- Bump `VERSION` (X.Y.Z) first on `dev` after every merge; CI `version-check` fails otherwise.
- `tally/esp/FIRMWARE_VERSION` = the firmware's `FW_VERSION` (an integer the lights report); bump it with
  `#define FW_VERSION` in `WsTally.ino` when the firmware changes (`build-firmware.sh` checks they match).

## Tests

`python3 -m venv .venv && .venv/bin/pip install pytest pytest-xdist websockets==15.0.1 websocket-client`,
then `.venv/bin/python -m pytest -n auto tests/python`. Never a secret (`secrets.h`, WiFi, OTA password)
in git, a test or a log.

## Playbook router

- everything tally (protocol, firmware, services, OTA, two boards) -> `.claude/rules/strih-tally.md`
  (auto-loads on its `paths:`)

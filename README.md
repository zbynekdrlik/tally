# tally

Camera tally lights for the AV rig: the strih OBS program (red) / preview (green) camera on each
camera's light.

- `tally/esp/` — the ONE firmware of every light (ESP8266 ring, ESP32-S3 8x8 matrix); see its README.
- `scripts/strih_tally.py` — `strih-tally`: the WebSocket relay on :9240 + the obs-websocket client
  (`GET /state`, `GET /api/status`).
- `scripts/cambox_tally.py` — `cambox-tally`: drives a light over its cambox's USB, updates its firmware.
- `scripts/rig_contract.py` — dcontroller's rig-service contract v2 for both services: `GET /api/status`
  + `PUT /api/state` (on/off) on :9247, the machine from `/etc/mediabox/machine.json`.
- `scripts/tally-set-id-of.py --host <strih> <letter> <n>` — move a WiFi light to another camera by its letter.
- `systemd/` — the units.

Releases (`vX.Y.Z`) carry `tally-firmware-vX.Y.Z.tar.gz`, the three firmware images,
`tally-service-vX.Y.Z.tar.gz` and `SHA256SUMS`. camera-box installs a pinned release on the rig.

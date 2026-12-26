---
paths:
  - "scripts/strih_tally.py"
  - "scripts/strih_tally_decision.py"
  - "scripts/cambox_tally.py"
  - "scripts/rig_contract.py"
  - "scripts/tally-set-id-of.py"
  - "scripts/package-release.sh"
  - "systemd/**"
  - "tally/**"
  - "tests/python/**"
  - ".github/workflows/**"
---

# strih-tally: the camera tally lights driven by the strih OBS (issue 1417)

> **Moved from camera-box (camera-box#1599, tally#3, 14.12.2026).** Issue numbers below are camera-box's
> (`zbynekdrlik/camera-box#N`). tally DEVELOPS the firmware and the two services and publishes them as a
> release (`vX.Y.Z`: firmware dir tarball + images + service tarball + SHA256SUMS). camera-box INSTALLS a
> pinned release on the rig: `scripts/lib/strih-tally.sh` (setup-strih 16f, verify-strih 42),
> `scripts/lib/cambox-tally.sh`, `scripts/cambox-tally-deploy.sh`, `scripts/lib/tally-firmware.sh`,
> `scripts/tally-creds-exec.sh` and their tests stay there. A change to an install path, a file name in the
> release or the service's command line is a contract change: tell camera-box on a ticket there.

Owner, 12.10.2026: the ESP8266 tally lights on the cameras show the strih's program (red) and preview
(green) camera, taken directly from the strih OBS. Before, they hung on WsTally, a Windows/Node relay
fed by Bitfocus Companion. That day nothing answered as `atemrpi.local:9240` in SNV or PP, so the
tallies ran nowhere. Spec: `docs/superpowers/specs/2026-10-12-strih-tally-design.md`. Plan:
`docs/superpowers/plans/2026-10-12-strih-tally.md`.

## The pieces

| File | What |
|---|---|
| `scripts/strih_tally_decision.py` | pure: scene tree -> camera; state diff -> messages |
| `scripts/strih_tally.py` | the service: the :9240 relay + `GET /state`, the obs-websocket client, the resend + gray loops |
| `systemd/strih-tally.service.in` | system unit, `User=@USER@` filled with the operator at install |
| `systemd/strih-tally-mdns.service` | `avahi-publish -a -R atemrpi.local ${STRIH_TALLY_IP}` from `/etc/default/strih-tally` |
| `scripts/lib/strih-tally.sh` | setup-strih step 16f (install) + verify-strih item 42 (6 grade rows, issue 1578) |
| `tally/esp/WsTally/WsTally.ino` | the ONE firmware of every light (issue 1578), WiFi credentials below |

## The protocol (the firmware's, never change it)

The firmware hard-codes `tally.lan` (issue 1578; `atemrpi.local` before), port `9240`, path `/`, plain-text frames, a command and an
optional argument separated by one space.

| Frame | Direction | Meaning |
|---|---|---|
| `JOIN <hostname>` | tally -> server | on connect; hostname = ESP default + `-<tally id>`; logged with the IP |
| `TALLY-PVW <n>` | server -> tally | preview camera n, 0 = none |
| `TALLY-PGM <n>` | server -> tally | program camera n, 0 = none; the firmware keeps the OLD program as `trs` |
| `TALLY-TRS` | server -> tally | transition running: red on pgm, pvw and the previous pgm |
| `TALLY-LOCK 1\|0`, `SET-LUMINANCE <50..255>` | any client | yellow lock / brightness (EEPROM) |

- **Order: `TALLY-PVW` before `TALLY-PGM`** on every change and every resend, because `TALLY-PGM`
  shifts the stored program into `trs`.
- **Tally id = camera number.** The four DIP switches are ADDED as 1 / 2 / 3 / 4 at power-on (so ids
  1..10); the light blinks red that many times.
- Status blinks: blue = no WiFi, orange = no WebSocket. An orange blink on a camera = nothing answers
  `atemrpi.local:9240` from where the light is (check the mDNS row and the unit).

## The owner's scene rule (`strih_tally_decision.py`)

- A scene lights camera n when its ENABLED content, nested scenes and groups included, holds exactly
  ONE distinct camera n (`Cam 3`, or `Moderatori` = cam3 + a browser source). Several cameras
  (`MULTIVIEW`) or none (`Interkom`) light nothing (0).
- A camera is the NDI SOURCE name `CAM<n> (...)` of an `ndi_source` input, never the OBS input name.
- One `seen` set is shared across siblings: a scene reached twice is counted once, a cycle stops.
- Studio mode off -> preview 0.

## The service (`strih_tally.py`)

- **Relay:** a protocol text (JOIN, TALLY-*, SET-LUMINANCE) a client sends goes to every OTHER
  client, never back to the sender, and the server's own state is untouched by it (Companion can
  still send LUMINANCE / LOCK); any other text is dropped (logged once per client), and a frame over
  256 bytes closes its sender (the ESP8266 copies a whole frame into its small heap). JOIN names are
  cut to printable characters, 64 at most. A new client gets the current PVW + PGM at once (0/0
  before OBS was ever read); every client gets them again every 10 s, so a lost frame heals. One
  lock per connection keeps a PVW + PGM pair from interleaving with another send. A client whose send
  fails or takes over 2 s is dropped and logged.
- **OBS client** (`ws://127.0.0.1:4455`, no auth; a WS password makes it fail loud and retry):
  Identify with Scenes + Inputs + Transitions + SceneItems + Ui (1180). A program / preview / studio /
  event re-reads only those three (a cut must light quickly); a scene-item / scene-list / scene-name /
  input settings / input name event re-reads the whole tree (`GetSceneList`, `GetSceneItemList`,
  `GetGroupSceneItemList`, `GetInputList`, `GetInputSettings` per `ndi_source`). Requests go one at a
  time; events read meanwhile are queued and handled after, as ONE re-read (a collection load sends
  dozens).
- **Transitions** (review round 1): `SceneTransitionStarted` sends `TALLY-TRS`, and while it runs
  `TALLY-TRS` FOLLOWS every state change, and the 10 s resend sends only `TALLY-PVW` + `TALLY-TRS`
  (a resent `TALLY-PGM` would shift the stored program into `trs` again, review round 2): the firmware recolours on `TALLY-PGM`, so a
  TRS sent before the program change (OBS sends the start event first) would be undone at once.
  `SceneTransitionEnded` / `SceneTransitionVideoEnded` (or 15 s without either: an interrupted
  transition) sends the FULL state, which puts the lights back to red / green / gray. During a fade the
  firmware lights pgm, pvw and the previous pgm red (its `trs`).
- **OBS gone:** retry every 2 s (one log line per disconnect, not per retry); after 10 s without OBS
  `TALLY-PVW 0` + `TALLY-PGM 0` ONCE (no stale on-air red). A hung OBS (TCP open, nothing answering)
  counts as gone once the WS keepalive (5 s ping, 5 s timeout) drops it, so ~20 s in all. OBS back ->
  the new state as a diff.
- **`GET /state`** on :9240 (websockets `process_request`; a WS upgrade proceeds):
  `{pgm, pvw, program_scene, preview_scene, studio_mode, obs_connected, camera_inputs, tallies}`,
  camera_inputs = how many inputs map to a camera, tallies = `"<ip> <JOIN name>"`.
- Logs: every state change (`pgm a->b pvw c->d (program=… preview=…)`), JOIN / LEAVE with the IP, OBS
  connect / disconnect, the gray fallback.
- **`GET /api/status`** (issue 1579, dcontroller#202, airuleset `rules/av-rig-services.md`): the
  rig-service contract on the same :9240. `app`, `version` (the release's number, `rig_contract.RELEASE`,
  written by `package-release.sh`; `dev` = a checkout, tally#21), `run_id`, `health` (bad = OBS gone, warn = a lamp problem), `problems`, pgm/pvw/scenes,
  and `links` = one `kind: tally`, `direction: down` link per connected lamp: `to` = `cam<n>` (the JOIN
  name's `-<n>` suffix = the DIP id), `detail` = `program · <scene>` / `preview · <scene>` / `off`,
  `warn` after 3 connects in 10 min (the issue 1578 drop pattern). Pure builder:
  `strih_tally_decision.status_json`. A cambox USB bridge (`CAM7-usb`, `cam3-usb`) is the light on
  that cambox's USB: `to` = its camera, `driven_by: cambox`, no "no camera number" warn
  (`bridge_camera`, issue 1587; the Poprad 12.12.2026 false warn).

## Install + grade (strih role only; never stream-pp)

- `obs_box_step_applies 16f` is in the strih-only case of `scripts/lib/obs-box-role.sh`.
- **setup-strih step 16f** (`strih_tally_install`): apt `python3-websockets python3-websocket
  avahi-utils` only when missing, an import preflight of `websockets.asyncio`, the two python files into
  `/usr/local/lib/camera-box` (flat, 0644), both units into `/etc/systemd/system`, the default file;
  each written only when it differs (`strih_session_apps_put`). Both units are hardened
  (`NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`); avahi-publish still runs
  as root (a `DynamicUser` needs the avahi D-Bus policy checked live first). Then daemon-reload after a write,
  `try-restart` of a unit whose files changed (only a running one), `enable --now` of a unit not yet
  enabled, else `start`. NOT enable-only: tally is production function with no TEST/EVENT dependency.
- **verify-strih item 42** (`strih_tally_grade_report`, 4 rows): `(tally-units)` enabled + active +
  files match; `(tally-port)` /state answers with `obs_connected=true` and at least
  one mapped camera input; `(tally-mdns)` `atemrpi.local` resolves to this box's STRIH_IP and nothing
  else (avahi-resolve returns one answer, so another device shows as its address); `(tally-obs)` the service's program scene =
  OBS's own `GetCurrentProgramScene` (read twice on a mismatch, a cut can land between the reads).
- **A second device answering `atemrpi.local` on the venue LAN breaks the tallies** (they may dial
  it): avahi-publish logs a collision and exits (Restart retries), and `(tally-mdns)` names the other
  address. The old WsTally host must stay off, or be renamed.
- **setup-strih.sh and verify-strih.sh are at their 1000-line budget.** Step 16f / item 42 are one
  gate + one lib call each; the room came from moving the 16e / 41 comment text into the
  strih-program-audio.sh header and putting their `else` branches on one line.

## The firmware (issue 1578)

- **One sketch, both venues.** Before 7.12.2026 the lights ran builds that were not in the repo: their
  parsers read `TALLY-PGM1` / `TALLY-PGM2` (so a light reading the ME1 form never saw what the server
  sends) and one dialled a fixed IP. Read the strings of a light's flash backup to see what it runs
  (`strings -n 4 <backup.bin> | grep TALLY-`).
- `tally.lan` = the venue's strih on BOTH routers (SNV -> strih-snv, PP -> strih-pp): unicast DNS, so
  `strih-tally-mdns` (`atemrpi.local`) only serves lights not yet reflashed.
- WiFi radio kept awake (`WIFI_NONE_SLEEP`), `persistent(false)`, auto-reconnect; no print in the
  hot loop (a per-loop UART print blocks and starves the WebSocket).
- Logs on the USB port (UART0, 115200): `[link]` every 10 s, connect/disconnect with RSSI, pongs.
- **v18 (tally#1): only 30 s without ANY word from the relay (pong or frame) cuts the connection** (`tally_relay_silent`);
  the library's own cut on late pongs is off. The relay's keepalive waits 40 s for a light's pong
  (`LIGHT_PONG_S`, must stay above the light's 30 s). The rig WiFi stalls for seconds (3.7 s ping, 22.12.2026) and TCP's
  retransmit backoff stretches that: a pong was 26 s old while frames still arrived. In `[WSc] Disconnected!`,
  `pong_age` + `frame_age` both ~30 s = the light gave up; else the relay or the WiFi ended it. Bench: DROP one
  light's tcp/9240 on the strih for 11 s. `/api/status` read once a minute misses most drops; count `LEAVE` lines.
- Build + flash from dev1: `tally/esp/README.md`.

## The firmware credentials

`tally/esp/WsTally/WsTally.ino` reads `WIFI_SSID` / `WIFI_PASS` from `#include "secrets.h"`, which is
git-ignored; `secrets.h.example` is the committed template. The real venue WiFi values never go into
git, a ticket, a test or a log. Build steps: `tally/esp/README.md`.

## Check it live

- `curl -s http://<strih>:9240/state` while switching scenes in OBS (pgm / pvw follow).
- `journalctl -u strih-tally -n 50` (JOIN lines when a tally powers on) and `-u strih-tally-mdns`.
- `avahi-resolve -4 -n atemrpi.local` from another LAN host = the strih's IP only.
- `sudo ./scripts/verify-strih.sh --box <box>`: item 42 four PASS rows.

## Tests (pytest)

- `tests/python/test_strih_tally_decision_1417.py`, `test_strih_tally_service_1417.py` (real
  `websockets` server + clients against a fake OBS; `asyncio.run`, no pytest-asyncio),
  `test_strih_tally_install_1417.py` (the lib under `set -euo pipefail` with fake systemctl / apt /
  resolver / OBS reader and a real local HTTP server for /state), `test_strih_tally_firmware_1417.py`.
- CI's python-tests job installs `websockets==15.0.1` (the Ubuntu 26.04 version). dev1's system python
  has no websockets and PEP 668 refuses `pip --user`: run the service test from a scratch venv
  (`python3 -m venv --system-site-packages <dir>; <dir>/bin/pip install websockets==15.0.1`).
- A unit TEMPLATE's comment must not spell its own placeholder (`@USER@`): the render only fills the
  `User=` line, so a comment copy survives into the installed unit (caught by the first install test).

## Router entry (moved from CLAUDE.md, issue 1552)

- strih-tally camera tally lights (issue 1417: the ESP8266 tallies show the strih OBS program red / preview green; `scripts/strih_tally.py` = the WsTally-protocol relay on :9240 + an obs-websocket client + `GET /state`, the pure scene -> camera rule `scripts/strih_tally_decision.py` (exactly ONE distinct camera by its NDI source name `CAM<n> (...)`, nested scenes + groups, enabled items only), TALLY-PVW before TALLY-PGM, a 10 s resend, gray after 10 s without OBS; `atemrpi.local` announced by `strih-tally-mdns.service`; setup-strih step 16f / verify-strih item 42 via `scripts/lib/strih-tally.sh`, strih role only; the unchanged firmware in `tally/esp/` with its WiFi credentials in a git-ignored `secrets.h`) -> `.claude/rules/strih-tally.md` (auto-loads on its `paths:`)

## Light on the cambox USB: USB first, WiFi fallback (issue 1578, owner 8.12.2026)

- A light plugged into its cambox's USB is driven over USB; its own WiFi WebSocket is only the
  fallback. Hand cameras without a cambox (Teradek) stay on WiFi.
- Firmware (`tally/esp/WsTally`): a text line on Serial within 5 s makes USB the active source and
  WebSocket frames are ignored (`[WSc] ignored (USB is the active source)`); 5 s without a line
  (`[src] wifi`) falls back. `PING` lines keep USB active without changing the light.
- Cambox side: `scripts/cambox_tally.py` (stdlib, installed as `/usr/local/sbin/cambox-tally`,
  `systemd/cambox-tally.service`, cores 0-2) joins the relay as `<hostname>-usb`, forwards
  `TALLY-*`/`SET-LUMINANCE` lines to the CH340 tty (USB id 1a86) and sends `PING` every second
  while the relay is up. Relay or service down = no PING = WiFi takes over by itself.
- `setup-device.sh` [tally-usb] installs + enables it (`scripts/lib/cambox-tally.sh`);
  `verify-device.sh (be)` grades copy sha, enabled, active. No light plugged in = it waits quietly.
- Flash a light from dev1: build with arduino-cli (esp8266 core 3.1.2), write `secrets.h` through
  `airuleset.py secret exec` (never by hand), `esptool.py write_flash 0x0 <bin>` at 230400.

## Firmware v3 updates: cambox USB + strih OTA (issue 1578, owner 8.12.2026)

The protocol and the power-cut safety: `tally/esp/README.md` "Firmware v3". The rules the code keeps:

- **No rig-mode / event gate.** Updates run in TEST and EVENT alike: at an event every light is switched
  on and the old ones must come up by themselves (owner ROZHODNUTÉ 8.12.2026). `strih_tally_decision.ota_verdict`
  takes no rig mode; a test pins its signature.
- **Never START a flash/OTA while the light shows PGM (red) or PVW (green).** Wait until gray, no hold
  time. A light that does not answer `VERSION?` (blank, broken) is flashed at once over USB (recovery), on
  air too: it shows nothing (owner, 23.12.2026, tally#15).
- **An UNKNOWN tally state is never gray** (review 8.12.2026): the cambox `Keeper.tally_known` is false
  until a `TALLY-PGM/PVW` frame arrives after the relay connected and again whenever the relay is lost;
  the strih skips its OTA round while `state is None` (OBS never read). This holds for a recovery flash
  too: a v1 light may be showing red over its WiFi while the cambox cannot see the relay.
- **Accepted window:** a flash started on gray runs to its end (esptool up to `FLASH_TIMEOUT_S`, the OTA
  up to `OTA_TIMEOUT_S`); if the camera is cut to program meanwhile, that light shows violet, not red,
  until the flash ends. The cambox does not read the relay during its flash.
- **The recovery flash takes the first CH340 (USB id 1a86) or Espressif (303a) tty** (`find_light`,
  ttyUSB* then ttyACM*): a cambox carries only the tally light on such a port. Another CH340 / ESP32
  serial device on a cambox would be flashed after 8 s of silence: give `--device` in the unit then.
- **A blank board does not read its USB** (tally#15, cam2, 23.12.2026): the tty fills in ~7 s and `os.write`
  gives EAGAIN. That is a silent light on its way to the recovery flash, never an unplugged one. Unsent bytes
  are flushed before a close (`close_serial`), else the close waits 30 s.
- **SET-WIFI / SET-OTA are followed by a fresh `VERSION?`** (`Keeper.reask`), and the firmware skips an
  unchanged SET-WIFI (no EEPROM write, no reconnect) and reports VERSION after it: a stored value is never
  re-sent on a stale `wifi=none`.
- **Violet = updating, do not unplug:** over USB the cambox sends ONE `UPDATING` line right before
  esptool; over WiFi the firmware's own OTA handler blinks violet with the progress.
- **Once per hour per light**, never a tight retry: `FLASH_FAIL_HOLD_S` (cambox, per tty) /
  `OTA_EVERY_S` (strih, per light IP). A silent light after a flash counts as failed.
- **espota rc 0 = sent, not taken** (light C, 20.12.2026: rc 0, still v11). The strih logs `OTA ... done`
  only on the light's JOIN with the new firmware, `FAILED` without one in `OTA_CONFIRM_S` (120 s).
- **Secrets:** `/etc/camera-box/tally-wifi.conf` (root 0600, `tally_fw_conf_write`, env only, never argv)
  is read by both units through `LoadCredential=tally-wifi:` (the file always exists: a missing source
  fails the unit). The strih service hands the OTA password to espota on STDIN (`OTA_RUNNER`), never
  argv or a log; the cambox sends `SET-WIFI`/`SET-OTA` to the light and logs only "(from the credential,
  not logged)". On dev1 the values come from `~/.secrets/rig-wifi-ssid`, `rig-wifi-password` and the OTA
  file through `airuleset.py secret exec --file <path> --env NAME -- <script>` (one exec per file).

| Piece | What |
|---|---|
| `scripts/lib/tally-firmware.sh` | the artifact dir + conf paths, fetch (`TALLY_FIRMWARE_DIR`, else gh), install, conf write, the grade |
| `scripts/cambox_tally.py` `Keeper` | `VERSION?`, `SET-ID`, `SET-WIFI`/`SET-OTA`, the USB flash (`flash_reason` / `flash_blocked`) |
| `scripts/cambox-tally-deploy.sh` | one LIVE cambox: stage over one tar, ONE rw window (`cambox_tally_live_program`), verified ro close, start after it; the secrets in the stdin program text; no rig lease (only cambox-tally restarts) |
| `scripts/strih_tally.py` | the light list from JOINs (`/state` `lights`, `duplicate_ids`, `firmware`), a DUPLICATE line per change, `ota_loop` (5 s, at most one push per round, bounded by `OTA_TIMEOUT_S`) |
| `scripts/lib/strih-tally.sh` | step 16f also writes the conf (a changed value restarts the service) and installs the artifact (a fetch failure = WARNING); item 42 grows to 6 rows: `(tally-firmware)`, `(tally-lights)` (FAIL on a duplicate id) |

- **setup-strih runs as root without a gh login:** give the artifact with
  `sudo --preserve-env=TALLY_FIRMWARE_DIR,CAMBOX_TALLY_WIFI_OTA ./scripts/setup-strih.sh ...` (dev1
  stages the artifact on the box), else the firmware row stays FAIL until a re-run.
- **ESP8266 OTA needs the light to reach the strih on TCP 9241** (espota's fixed host port; the strih has
  no firewall, `strih_dante_leg_nat_problems`). EEPROM (WiFi, OTA password) survives an OTA update; the
  `SET-ID` id is RAM only, so a light leaving its cambox shows its DIP id again.
- Tests: `test_strih_tally_lights_1578.py` (parse_join, duplicates, ota_verdict table, the OTA round with
  a fake espota: wait on pgm/pvw, once per hour, password never in argv/log, a hung push killed),
  `test_strih_tally_install_1417.py` (the conf, the artifact, the two new rows),
  `test_cambox_tally_update_1578.py`, `test_cambox_tally_deploy_1578.py` (the live program on the
  issue-1407 fake ro box).

## Two boards: the ESP8266 ring + the ESP32-S3 8x8 matrix (issue 1587, owner 10.12.2026)

The board table, the image names and the flash commands: `tally/esp/README.md` "Two boards". The rules
the code keeps:

- **One sketch, one FW_VERSION (4), one protocol.** The per-board `#if` block at the top of
  `WsTally.ino` is the only place a board differs. `VERSION` and `JOIN` end with `board=`; a light
  without it (v2/v3) is an ESP8266.
- **Image choice:** the light's own `board=` wins; a light that never answers is taken by its USB id
  (`LIGHT_USB_CHIPS`: 1a86 -> esp8266, 303a -> esp32s3). A board the artifact has no image for is left
  alone (`flash_blocked`). esptool 4.14's `--chip esp32s3` refuses another chip on the port.
- **The parsers accept unknown `key=value` fields** (`parse_version`, `parse_join`): a later field
  must never read as a silent light, which means a recovery flash.
- **Deploy order:** a cambox still on the v3 `cambox_tally.py` reads a v4 ESP8266 light's VERSION
  (with `board=`) as no answer and recovery-flashes it back to v3, once per hour. Update the camboxes
  together with the strih (`fleet-relay-upgrade.md`).
- **src:** `usb` = its cambox drives and updates it; `dip` / `nvs` / `none` = a WiFi light the strih
  may update over the air (`strih_tally_decision.WIFI_SOURCES`).
- **The esp32 core's espota (3.3.13) is not the esp8266 one:** SHA-256 + PBKDF2 auth, a `md5_target`
  argument before the file, and `serve()` reads the module globals `TIMEOUT` / `PROGRESS` that only its
  own `main()` sets: `OTA_RUNNER` sets main()'s defaults, else it dies with a NameError (found by a
  local push to a fake device that checks the 3.3.13 handshake). The S3 listens on 8266
  (`ArduinoOTA.setPort`), like the ESP8266.
- **The live cambox program embeds `tally_fw_src_ok` / `tally_fw_install` by `declare -f`**: it also
  needs `declare -p TALLY_FW_IMAGES`, or the box gets no image at all (an empty list grades nothing;
  `tally_fw_src_ok` now refuses an unset list).
- **The matrix brightness is always capped** (`cappedBrightness`, `BRIGHTNESS_CAP` 24 since v7): Waveshare warns
  that a bright matrix overheats the board; a test refuses any uncapped `setBrightness`.
- **Build:** `build-firmware.sh` installs both cores (esp32 3.3.13 is ~1.15 GB of tools in CI) and
  pins esptool 4.14.0 + intelhex 2.3.0 by sha256 (a commit touching those pins needs
  `# airuleset:secret-ok <sha256 pins of public downloads>` on `git add` / `git commit`).
- **Open until a board is on the bench:** the GPIO, the colour order and `MATRIX_ROTATION` come from
  Waveshare's demos (the owner's board may be a clone); read the first delivered board back live
  (`lsusb` 303a:1001, red is red, the digit upright) before any rollout.
- Tests: `test_tally_matrix_1587.py` (the header compiled as C and C++ on the host),
  `test_tally_two_boards_firmware_1587.py` (sketch pins, the build with a fake arduino-cli + downloads,
  the pin refusal), `test_cambox_tally_two_boards_1587.py` (detection, VERSION, image choice, a pty run
  flashing a silent S3, the live deploy installing the S3 set), `test_strih_tally_two_boards_1587.py`
  (JOIN board, the OTA verdict, both espota signatures).

## The S3 matrix in the field: v5-v10 (issue 1587, owner 11.12.2026)

- **Colour order: `NEO_RGB`** on the delivered Waveshare-design boards (NEO_GRB showed red as green).
- **Every light has a LETTER** (`SET-LETTER <A-Z>` over USB, EEPROM 168/169; `letter=` in VERSION and
  JOIN). For 10 s after power-on or a new number the matrix alternates letter + number; then the plain
  tally. `scripts/tally-set-id-of.py --host <strih> <letter> <n>` re-assigns a WiFi light through strih-tally's
  `SET-ID-OF` relay; a light its cambox drives keeps the cambox's number.
- **On a cambox USB the light turns its WiFi radio off** after 10 s of USB lines and back on the moment
  USB goes silent (5 s), so it never goes dark.
- **Never lower the S3 CPU clock.** The 64-pixel stream is 1536 RMT symbols in 48-symbol blocks,
  refilled by interrupt; at 80 MHz with the WiFi on the refill came late and the matrix showed
  scrambled glyphs at full brightness (v7 -> v8). Heat is cut by the 24/255 LED cap, the 2 ms yield per
  loop pass and the radio off on a cambox; `temp=` on the S3 link line measures it
  (22.12.2026, full red: 47 C on USB with the radio off, 66 C steady after 2 h on WiFi; guard from 70 C).
- **esptool's reset after a flash is a USB chip reset** (`rst:0x15 USB_UART_CHIP_RESET`), not a power-on;
  v9 does one `esp_restart()` on `ESP_RST_USB` / `ESP_RST_JTAG` so the LEDs start clean.
- **A cambox flash writes the merged image, which clears the S3's NVS**: WiFi / OTA / id come back from
  the cambox, the letter from `Keeper.carry_letter` (the VERSION before the flash, sent back once). A
  strih OTA writes the app only and keeps NVS (letter included).
- **A new S3 light gets its letter by itself** (tally#15, v0.1.11): its cambox reports
  `LIGHT-LETTER <MAC's last 6> <A-Z|->`, strih-tally answers `SET-LETTER <MAC> <letter>` with the light's
  own earlier letter or the first free one and keeps `letters.json` (letter -> MAC) beside `wanted.json`.
  Unique per venue only: SNV and PP have a table each. Rings (C3, ESP8266) get none.
- **A board that looks broken: probe it** with a no-WiFi sketch that paints each row one solid colour
  (red, green, blue, white, repeated). One delivered board (D4:05:92:41:18:20) was broken from row 3,
  which only a full-matrix picture shows (a pixel-0..10 probe and the letter glyphs looked fine).
- **The idle dot needs its own colour on the matrix** ((255, 200, 150) under the 24/255 cap); the ring's
  (100, 80, 60) is ~4 % there and reads as "not running".
- An old ESP8266 light whose stored OTA password is not the strih's derived one fails the strih OTA with
  `Authentication Failed` (retried hourly); its cambox USB update sends the current password first.

## vswitcher instead of OBS (tally#14, 23.12.2026)

- `strih_tally.py --vswitcher ws://127.0.0.1:8780/api/v1/ws` follows vswitcher's API v1; without it OBS
  (`--obs`). One source, never both: the unit's command line decides, camera-box owns it.
- `obs_connected` in `/state` and `/api/status` means the source in use; `source` says which.
- In a fade the lit camera is the target (`program`), as with OBS. A camera fading out to a page stays red
  until it is gone, because vswitcher still lists it alone.
- Try it against vswitcher's simulator, http://10.77.9.195:8780 (`POST /api/v1/program`, `/preview`, `/take`).

## v11: the stored WiFi's fingerprint, SET-WIFI on a new password (issue 1595, owner 13.12.2026)

The rig WiFi gets a new password and keeps its SSID. Before v11 a cambox sent `SET-WIFI` only on
`wifi=none`, so a light on the old WiFi stayed on it, and nothing reported which WiFi a light held.
- **`VERSION` carries `wififp=<8 hex>` right after `wifi=`** (`-` = none): the first 4 bytes of SHA-256
  over the raw bytes `ssid TAB password` of the WiFi in use. It covers the password, since the SSID
  alone does not change.
  - Light: `tally/esp/WsTally/tally_wifi_fp.h` (pure C, FIPS 180-4; each core's own SHA cannot run in
    the host test). `build-firmware.sh` copies it.
  - Cambox: `cambox_tally.wifi_fingerprint`.
  - `tests/python/test_tally_wifi_fp_1595.py` compiles the header as C and C++ and checks both sides
    against hashlib: a pinned vector, every SHA-256 block boundary, UTF-8.
- **The Keeper sends `SET-WIFI` when the light holds no WiFi, or another WiFi than the credential's**
  (the same SSID with the old password included). `SET_SECRET_EVERY_S` still limits a light that does
  not take it. A v3..v10 light (no field) keeps the old rule, and an older cambox reads a v11 VERSION fine
  (`parse_version` ignores unknown fields).
- **The report:** one journal line per change, `light WiFi: the credential's WiFi` / `another WiFi than
  the credential's` / `no WiFi` / `a WiFi it cannot fingerprint (firmware vN)`.
  `journalctl -u cambox-tally | grep 'light WiFi'` on each cambox shows which lights carry the new WiFi.
  The fingerprint's VALUE never goes into the journal (`wififp=(hidden)`): it is a fast 32-bit check of
  the password.
- **A wrong credential on a cambox takes a light's WiFi away** (SNV, 22.12.2026: an install put the OLD
  password back at 00:04, the AP runs the NEW one): a light before v16 on that USB lost its WiFi fallback,
  a v16 one joined its other stored network. `wifi=4` right after USB goes silent = check the credential first.
- **The credential is read at service start:** a changed `tally-wifi.conf` moves the lights only after
  `cambox-tally` restarts (the deploy restarts it).
- **Before v16 a light stored ONE WiFi, so the order was the opposite of the shading boards** (v16 keeps
  3, see "v16" below): change the cambox `tally-wifi.conf` AT or AFTER the AP switch, never before. Before the switch every light on a cambox USB
  would take the new password and lose its WiFi fallback (relay or service down, cable pulled). A
  WiFi-only light plugged in then goes dark until the switch.
- **`setWifi()` only stores while a cambox has the radio off** (issue 1587); `wifiStation()` joins the
  stored WiFi when USB goes silent. Before v11 a SET-WIFI turned the radio on for the rest of the USB
  session.
- **A WiFi-only light gets the new WiFi only over USB.** After the switch, plug it into any cambox once;
  the strih OTA brings v11, never a WiFi.
- **A pty test of the real `cambox_tally` loop must give it a relay that REFUSES at once** (a bound,
  then closed `127.0.0.1` port), never a TEST-NET address: each connect attempt blocks the loop for
  `CONNECT_TIMEOUT_S` (1 s) every 2 s, so the light's answers are read late and the test races its kill
  (`test_tally_wifi_fp_1595.py`).

## Fixing a light at an AWAY event (owner 12.12.2026)

- The tally lights are NOT under the event freeze: fix them live during a service (the rest of the rig
  stays frozen).
- A light takes firmware from the venue boxes: strih OTA over WiFi, its cambox over USB. A broken light
  plugged into a cambox is recovered from the image already on the cambox. Only a NEW image must reach
  strih + the camboxes.
- **Reaching the away rig is remoteos's job, not camera-box's** (owner 12.12.2026: "nemalo by to byt
  transparentne ... ty sa o to vobec nemas starat"): zbynekdrlik/remoteos-mcp#170 makes the fleet gateway
  reach the SNV rig behind companion-snv. The ssh rule below is camera-box's INTERIM for its own headless
  ssh scripts only; delete it from dev1's `~/.ssh/config` once remoteos-mcp#170 is live.
- dev1 stays home. The rig keeps 10.77.9.x, the same /23 as dev1's own church LAN, so a direct ssh would
  look for the boxes on the church LAN. companion-snv travels with the rig (owner 12.12.2026) and is
  reachable on its tailscale address: dev1's `~/.ssh/config` sends ssh to strih, stream and cam1-7
  through it (`ProxyJump newlevel@100.122.204.47`) whenever the box does not answer :22 directly
  (`Match host ... !exec "nc -z -w 2 %h 22 >/dev/null 2>&1"`; the probe must stay silent, scripts parse
  ssh's stderr). Check with `ssh -G <strih address> | grep -i proxyjump` (the address from the fleet
  table, `obs_fleet_host strih-snv`).
- Proven 12.12.2026 by forcing the probe to fail: an ssh to strih-snv landed there from companion-snv's
  LAN address, and the same jump reached CAM7.
- Over mobile data keep transfers small (a firmware image, scripts); never video.

## Rig-service contract v2: the machine + on/off (tally#5, dcontroller#260, owner 14.12.2026)

The contract text lives in dcontroller (`docs/rig-service-contract.md`); never restate its fields here.
The rules the code keeps:

- **ONE implementation, `scripts/rig_contract.py`** (stdlib), used by both services: `GET /api/status`
  (the service's status + `contract: 2`, `machine`, `state`, `switchable: true`) and `PUT /api/state` on
  **TCP 9247** (`--api-port`). Not :9240: websockets 15 parses GET only (`http11.py` "unsupported HTTP
  method"), so a PUT never reaches the relay port. Not 9241: espota's host port for the strih OTA.
  strih-tally's `:9240 /api/status` stays (same body while on) for the readers that use it today.
- **machine** = mediabox's `/etc/mediabox/machine.json` `{name, addresses}`, else `--machine-name` +
  `--machine-address` (repeatable); never the hostname. Neither = no `machine` field (contract §7), one
  WARNING at start. Addresses: IPv4 only, no loopback / link-local.
- **Off, strih-tally:** the OBS client, the resend / gray / OTA loops cancelled, the :9240 relay closed
  (every light disconnected), state forgotten; `health: ok`, no links. On = `_start()` again on the same
  port. **Off, cambox-tally:** the light's tty closed (it falls back to its own WiFi after 5 s), the relay
  left, a `Gate.sleep(1)` idle loop; `health: ok`, `light: null`.
- **Kept across a restart:** `state.json` in the unit's StateDirectory (`strih-tally`, `cambox-tally`),
  fsync + rename, a broken file kept as `.bad` and read as on. No StateDirectory = an off is REFUSED
  (400): an off that a restart would undo is not an off.
- **One change at a time:** a second PUT while one applies = 409, nothing queues. cambox-tally's loop can be
  inside a firmware flash (up to 3 min): the PUT waits `SWITCH_TIMEOUT_S` (15 s), then 400 "try again" and
  the request is taken back. Every applied change is logged `state on -> off by <ip> (<User-Agent>)`.
- **On/off must always match what runs** (review 15.12.2026): strih-tally's `start_server`, `set_on`
  and `close` run under ONE `asyncio.Lock`; an on whose relay start fails stops what it started and
  stays off; no switch is taken once `close()` began; the contract API starts AFTER the relay; a
  cancelled OTA push kills its espota child (off = nothing sent to the rig).
- **No write token** (the rig LAN already takes the relay's unauthenticated `SET-ID-OF`); if one comes it
  lives in a root-only credential, never a log (§5).
- **A test that runs a service's `main()` passes `--api-port 0 --machine-file ''`**: the default 9247 is
  shared, so two parallel pytest workers collide on it (found with `-n auto`).
- **Install (camera-box's):** `rig_contract.py` goes beside `strih_tally.py` in `/usr/local/lib/camera-box`,
  and on the cambox into `/usr/local/lib/camera-box` too (cambox-tally, installed as
  `/usr/local/sbin/cambox-tally`, adds that dir to `sys.path`).
- Tests: `tests/python/test_rig_contract_5.py` (machine, state file, the HTTP codes, 409, strih off/on with
  a real relay, the cambox loop releasing a pty light).

## v12: LINK, roaming, the heat guard (tally#1, tally#2, 15.12.2026)

- **`LINK` is a light-to-strih report, never relayed**: strih-tally handles it BEFORE the relay filter
  (`decision.parse_link`, out-of-range fields dropped) and stores it on the light; `rssi_dbm` / `temp_c`
  are in every lamp link (None until a v12 light reports). Add a new light-only report the same way.
- **Roam decision is pure** (`tally_roam.h`, host-tested as C and C++): weak = below -70 dBm, move only
  to the same SSID, another BSSID, >= 8 dB stronger (no hopping); the scan is async and freed on every
  path; never while a cambox holds the radio off.
- **A roam pins the station** (`begin()` with a BSSID; auto-reconnect then tries only that AP):
  `roamUnpin` joins without a BSSID after 15 s with no link. A roam disconnects first, null-checks
  `WiFi.BSSID()`, reads the WHOLE scan (keeps only its own SSID), never scans or moves while the light
  shows pgm / pvw (`onAir()`), backs off 10 min after a scan with nothing better, and drops a scan with no
  result in 15 s (an ESP8266 radio switched off mid-scan never reports done). Review 15.12.2026.
- **Heat guard** steps the S3's `heat_cap` (starts at `BRIGHTNESS_CAP`, only ever lower; 3 C hysteresis via
  `tally_heat_step_next`; NAN or the -273 sentinel never moves it) and redraws on a
  step change; the ESP8266 has no sensor, its cap never moves.
- **Still a bench item:** a real heat soak and a real roam between two APs of the rig WiFi; the code is
  proven by host tests + the CI build of both images only.
- Tests: `tests/python/test_tally_roam_heat_12.py`.


## The ESP32-C3 ring light: a third board (tally#2, PP 16.-18.12.2026)

- **Wiring, read from the friend's firmware and confirmed by eye:** 7 WS2812 GRB on GPIO6 (pixel 0 =
  centre), GPIO7 driven low, GPIO9 = the BOOT button. No DIP switches: the number comes from the cambox
  (`SET-ID`, stored in NVS) or the button (v14: hold 1 s = show it, then short presses within 6 s = next
  number 1..8; a short press otherwise = brightness).
- **Same USB id as the S3 (303a:1001).** VERSION says `board=esp32c3`; a SILENT 303a light is asked by
  `detect_board` (esptool 4.14 `--chip auto ... --after no_reset chip_id`) before its recovery flash.
- **After a flash esptool must use `--after watchdog_reset` on a C3** (`AFTER_FLASH`): `hard_reset` leaves
  it in its download mode.
- **A light with the friend's "tally-c3" firmware switches its USB off ~1 s after power-on:** nothing can
  flash it unless the BOOT button is HELD while it is plugged in (download mode stays on USB).
- **Build:** `FQBN_C3="esp32:esp32:esp32c3:CDCOnBoot=cdc,FlashMode=dio"`; the sketch uses ~95 % of the
  1.25 MB app slot (default partitions, two OTA slots): a growing feature needs a partition decision.
- **After any cambox flash** the bridge rejoins the relay and sends no line for `POST_FLASH_QUIET_S`:
  an S3 written to while it booted stayed deaf on USB (cam2 + cam5, 17.12.2026) until a reset.
- **PP rig WiFi = the NEW password** (measured 18.12.2026 on cam7's light: old = `wifi=4` connect
  failed, new = joined strih-pp, -75 dBm).
- **v15 (owner 18.12.2026, from the friend's firmware, github.com/gavalierm/WsTally):** the C3's onboard
  WS2812 (GPIO7) gets one black frame (`rgbLedWrite`) before the pin is held low (low alone never turns
  off a latched WS2812); the idle dot flashes orange 40 ms on every `TALLY-PGM/PVW` (heartbeat, gray
  only, never red/green); the button: LEDs fill while held, the number as white dots for 3 s (8 = every
  other LED), a new brightness in yellow for 1.5 s, steps 255/128/48/16. `SET-LUMINANCE` floor = 16 on
  the rings, 50 on the matrix; the idle gray never below 48; the value is stored 3 s after the last change.
  Pure parts in `tally_button.h` (`tests/python/test_tally_v15_2.py`). Multi-WiFi (his item 4) = own ticket.

## v16: several stored WiFi networks (tally#9, 18.12.2026)

- **Up to 3 networks, most recent first** (`tally/esp/WsTally/tally_nets.h`, pure C, host-tested as C
  and C++ in `tests/python/test_tally_nets_9.py`). `SET-WIFI` keeps its wire format: put at the FRONT,
  dedupe by SSID + password (NOT SSID alone: the rig keeps its SSID and changes the password, and both
  must survive), drop the oldest past 3. The friend's firmware dedupes by SSID; that would replace the old
  password, the exact case this exists for.
- **Slot 0 = the v2 EEPROM bytes** (magic [1], SSID [2..34], password [35..99]); slots 1-2 at 170 / 269,
  the same 99-byte shape, `EEPROM_SIZE` 368 (`static_assert`s pin it in the sketch). The ESP32 EEPROM
  (an NVS blob) expands with the old bytes kept and the new ones 0xFF (arduino-esp32 3.3.13
  `EEPROMClass::begin`), so a v15 light keeps its WiFi on the OTA update and slots 1-2 start empty.
- **`wififp=` = the FRONT network**, whichever one the light joined; VERSION adds `nets=<n>` after it.
  `cambox_tally.py` is unchanged (it re-sends SET-WIFI only when the front is not its credential): no
  camera-box contract change.
- **Join:** the timer is pure (`tally_join_step` in `tally_nets.h`, host-tested step by step incl. the
  millis rollover); `joinCheck` only carries out its actions (cancel scan / linked / failed / start scan /
  pick). 20 s (`TALLY_JOIN_TRY_MS`) without a link with 2+ stored = a failed try: disconnect, async scan
  (dropped after 15 s), `tally_nets_pick` = the seen networks, fewest failed tries, then the most recent;
  none seen / no scan result = all of them. A link clears the count and logs `[wifi] linked on <ssid>
  (network k of n stored)` once. One network stored = the v15 behaviour. Never with the radio off
  (cambox, `idle`); no NEW scan while USB is active (the radio goes off 10 s later) or a roam scan runs
  (`hold`), and a roam never starts during a join scan. `roamUnpin`, `wifiStation` and `SET-WIFI` restart
  the 20 s (`tally_join_begun`, which leaves `linked` to the steps: an ESP32 still reporting the old
  association right after `SET-WIFI` logs no false link-up); `SET-WIFI` with the radio on drops a join scan
  in flight first (`tally_join_cancel`).
  `wifi_ssid`/`wifi_pass` = the network in use (`net_cur`), the roam keeps to it.
- **ESP8266 scan caveat (core 3.1.2):** `scanDelete()` does not clear `_scanStarted`; a radio switched off
  mid-scan may leave every later async scan "running" until reboot (join then always picks blind after
  15 s, roam never moves). v16 never starts a join OR a roam scan while USB is active (the radio goes
  off only after 10 s of USB lines, a scan takes a few seconds); before v16 the roam scan had that exposure.
- **Sizes (v16 vs v15):** C3 app 1,251,783 of 1,310,720 B (95 %, +2.4 KB); S3 1,128,907 (86 %); ESP8266
  image 446,144 B (+1.9 KB).
- **Proven live 22.12.2026 (light C, SNV):** the front network's password was refused (`wifi=4`), the light
  joined the other stored one by itself.
- **v17: `tally_join_step` compares the elapsed time SIGNED.** `loop()` takes `now` at its start; a
  `begin()` later in that pass stores a later `millis()`, which v16 read as a try 2^32 ms old: the working
  network counted as failed each time USB went silent. Any timer started inside the pass has this trap.
- **Build all three boards locally (dev1, ~5 min the first time):** `tally/esp/install-arduino-cli.sh
  ~/.local/acli`, then `ARDUINO_CLI=~/.local/acli/arduino-cli tally/esp/build-firmware.sh <out>`; later
  builds add `TALLY_SKIP_SETUP=1` (cores + libs already installed). The "Sketch uses N bytes (P%)" lines
  are the S3 then the C3 app sizes; the ESP8266 prints its IROM/IRAM table.
- **Host-test drivers (C/C++ in a pytest string):** never print a call's result and the state it changes
  in ONE `printf` (`printf("%d n=%d", put(&n), n)`): argument evaluation order is unspecified, so gcc
  printed the OLD state. Store the result in a variable first, then print.

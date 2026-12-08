# Camera tally light firmware (ESP8266) — issue 1417

`WsTally/WsTally.ino` is the firmware of the camera tally lights: an ESP8266 (Wemos D1 style) with a
7-pixel NeoPixel ring. It is the owner's WsTally firmware with the venue WiFi credentials in a git-ignored `secrets.h`;
since issue 1578 it is the ONE firmware of every light at both venues.

- **Tally id = camera number.** The four DIP switches (pins 16 / 14 / 12 / 13) are read at power-on
  and ADDED as 1 / 2 / 3 / 4; the light blinks red that many times. Set them to the camera the
  light sits on.
- The firmware connects to `tally.lan:9240` (issue 1578; both venue routers resolve it to the venue's
  strih: SNV strih-snv, PP strih-pp), path `/`, as a WebSocket client (reconnect every
  5 s, heartbeat 15 s / 3 s / 2 misses). Both the name and the port are hard-coded: the server side
  announces exactly that name.
- **The server is `strih-tally`** on each Linux strih box (strih-snv, strih-pp): a relay on :9240
  plus a client of the strih OBS, which sends the program/preview camera. See
  `.claude/rules/strih-tally.md` and `scripts/strih_tally.py`.

## Build + flash (issue 1578: from dev1, the light on a dev1 USB port)

The lights are Wemos D1 mini boards with a CH340 USB serial chip (`/dev/ttyUSB*`). From dev1:

1. arduino-cli with the esp8266 core 3.1.2 (board URL
   `https://arduino.esp8266.com/stable/package_esp8266com_index.json`) and the libraries
   `WebSockets` + `Adafruit NeoPixel`.
2. The rig WiFi SSID and password come from the dev1 secret store through `airuleset.py secret exec`,
   written into the `secrets.h` of a 0700 scratch copy of the sketch and deleted after the compile:
   never into the repo, a log or a ticket.
3. `arduino-cli compile --fqbn esp8266:esp8266:d1_mini`, then the core's
   `tools/esptool/esptool.py --port /dev/ttyUSBn --baud 230400 write_flash 0x0 WsTally.ino.bin`
   (with `PYTHONPATH=<core>/tools/pyserial`; 460800 corrupted a read on one light).
4. Back up a light before its first flash: `read_flash 0 0x400000` (the 7.12.2026 backups of the
   cam1 and cam7 lights are in `~/.claude/work-products/tally-1578/` on dev1).
5. The log is on the USB port at 115200: `[link]` every 10 s (WiFi state, RSSI, channel, WebSocket,
   tally id, pgm/pvw), `[WSc] Connected/Disconnected` with RSSI, a line per heartbeat pong.

### Arduino IDE (alternative)

1. Arduino IDE with the ESP8266 board core (Boards Manager: "esp8266 by ESP8266 Community").
2. Libraries: **WebSockets** by Markus Sattler (`WebSocketsClient.h`) and **Adafruit NeoPixel**.
3. `cp WsTally/secrets.h.example WsTally/secrets.h` and fill in the venue tally WiFi.
   `secrets.h` is git-ignored: never commit it, never paste its values into a ticket or a log.
4. Open `WsTally/WsTally.ino` (the sketch folder name must match), pick the board, upload.

## Protocol (plain-text WebSocket frames, one command and an optional argument)

| Frame | Direction | Meaning |
|---|---|---|
| `JOIN <hostname>` | tally -> server | sent on connect; hostname = the ESP default hostname + `-<tally id>` |
| `TALLY-PGM <n>` | server -> tally | program camera n (0 = none); the previous program camera is kept as the transition camera |
| `TALLY-PVW <n>` | server -> tally | preview camera n (0 = none) |
| `TALLY-TRS` | server -> tally | transition in progress: red when the id is program, preview or the previous program |
| `TALLY-LOCK 1\|0` | any client -> tally | yellow lock on / off |
| `SET-LUMINANCE <50..255>` | any client -> tally | brightness, stored in EEPROM |

Colour after PGM/PVW: red when program == id, else green when preview == id, else gray (one LED).
Status blinks: blue = no WiFi, orange = no WebSocket. The server sends `TALLY-PVW` before
`TALLY-PGM`, because the firmware stores the old program camera on every `TALLY-PGM`.

## USB control, WiFi fallback (issue 1578, owner 8.12.2026)

A light plugged into its cambox's USB port is driven over USB; WiFi is only the fallback. The
wireless hand cameras behind a Teradek have no cambox and stay on WiFi.

- The USB serial port (115200, the same CH340 port as the log) takes the WebSocket's text frames, one per
  line (`TALLY-PVW n`, `TALLY-PGM n`, `TALLY-TRS`, `TALLY-LOCK 1|0`, `SET-LUMINANCE n`), plus `PING`.
- USB is the active source while a line arrived within 5 s: WebSocket frames are then ignored and
  logged as `[WSc] ignored (USB is the active source)`. The sender keeps it alive with `PING` at
  least every 2 s.
- 5 s without a USB line: the light follows the WebSocket again. Every switch logs `[src] usb|wifi`,
  and the 10 s `[link]` line carries `src=`.
- No blocking wait for WiFi at boot: a light on USB works with no WiFi at all (blue blink only when
  neither source is live).
- Proven on the two dev1 USB lights (8.12.2026): `[src] usb` on the first frame, WebSocket frames
  ignored, `[src] wifi` 5 s after the last line, `[src] usb` again on the next frame.

## Firmware v3: id, versions and updates (issue 1578, owner 8.12.2026)

- **No secret in the binary.** The WiFi and the OTA password live in EEPROM, set over USB only:
  `SET-WIFI <ssid>\t<password>`, `SET-OTA <password>` (an unchanged value costs no EEPROM write).
  The CI artifact `tally-firmware` (`build-firmware.sh`: `tally-firmware.bin`, `FIRMWARE_VERSION`,
  `flasher/` = esptool.py + pyserial + espota.py) is the ONE binary of every light.
- **USB-only lines:** `VERSION?` -> `VERSION <v> wifi=set|none id=<n> src=usb|dip ota=set|none`;
  `SET-ID <n>` (the cambox's camera number, RAM only, a change blinks the new id); `UPDATING` (violet
  "updating, do not unplug" until the flash resets the chip, back to normal after 2 min).
- **JOIN** carries the fields: `JOIN <host> id=<n> src=usb|dip fw=<v>`; a v1/v2 light sends only the host.
- **Who updates which light (TEST and EVENT alike, owner 8.12.2026):**
  - a light on a cambox USB: `cambox-tally` on that cambox flashes it over USB with esptool when its
    `VERSION` is older than the installed artifact, or when it does not answer `VERSION?` within 8 s
    (a v1/v2 or broken light: a recovery flash at once). The line `UPDATING` goes out right before
    esptool;
  - a WiFi light (`src=dip`) on firmware >= 3: `strih-tally` pushes the artifact with espota (ArduinoOTA,
    UDP 8266, the light connects back to the strih on TCP 9241); the light shows violet blinking with
    the progress;
  - a WiFi light on v1/v2 has no OTA: plug it into any cambox USB once (1 min).
- **Never started while the light shows program or preview** (red / green): the update waits until
  the camera is gray, with no hold time. One attempt per light per hour: a failed flash or push is
  never retried in a tight loop.
- **Power cut during an OTA update:** ArduinoOTA writes the new image into the FREE half of the flash
  and checks its MD5 before it marks it; a cut while uploading leaves the old firmware running. Only
  the few seconds in which the bootloader (eboot) copies the checked image over the old one are
  risky. Recovery from any half-written light: plug it into any cambox USB for 1 minute (the cambox
  sees no `VERSION` answer and flashes it at once), or flash it from dev1 as above.
- Deploy: `setup-device.sh [tally-usb]` / `scripts/cambox-tally-deploy.sh --apply --box camN` (one live
  cambox) and setup-strih step 16f install the artifact under `/usr/local/lib/camera-box/tally` and the
  root-0600 `/etc/camera-box/tally-wifi.conf` (SSID= / PASSWORD= / OTA=, from the env
  `CAMBOX_TALLY_WIFI_*` set through `airuleset.py secret exec`). Proven on the dev1 bench 8.12.2026:
  v2 -> v3 over USB through `cambox_tally.py --device`, `SET-ID` in `VERSION`, and v3 -> v4 -> v3 over
  WiFi through `strih_tally.Tally.ota_round` (wait on program, push on gray, `Result: OK`, WiFi + OTA
  password kept across the update).

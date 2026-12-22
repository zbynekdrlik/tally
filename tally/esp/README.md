# Camera tally light firmware (ESP8266 + ESP32-S3) — issues 1417, 1587

`WsTally/WsTally.ino` is the firmware of the camera tally lights: an ESP8266 (Wemos D1 style) with a
7-pixel NeoPixel ring. It is the owner's WsTally firmware with the venue WiFi credentials in a git-ignored `secrets.h`;
since issue 1578 it is the ONE firmware of every light at both venues. Since issue 1587 the same sketch
also runs the ESP32-S3 8x8 matrix lights (see "Two boards" below).

## Two boards (issue 1587, owner 10.12.2026)

| | old light | new light |
|---|---|---|
| board | Wemos D1 mini (ESP8266) | Waveshare ESP32-S3-Matrix design (owner's AliExpress 1005007117950999, Type-C) |
| USB | CH340, USB id `1a86`, `/dev/ttyUSB*` | native USB-Serial/JTAG, Espressif `303a`, `/dev/ttyACM*` |
| LEDs | 7-pixel ring on GPIO0 (pixel 0 = centre) | 8x8 WS2812B on GPIO14, progressive rows, GRB |
| id | 4 DIP switches at power-on; `SET-ID` = RAM only | `SET-ID` from its cambox, STORED (EEPROM = NVS bytes 166/167) |
| `src=` | `usb` / `dip` | `usb` / `nvs` (stored) / `none` (never assigned, id 0) |
| brightness | `SET-LUMINANCE` 50..255 as is | the same scaled to a cap of 40/255 (64 LEDs on one USB port, ~200 mA full red) |
| FQBN | `esp8266:esp8266:d1_mini` (core 3.1.2) | `esp32:esp32:esp32s3:CDCOnBoot=cdc` (core 3.3.13) |
| USB image | `tally-firmware.bin` at 0x0 | `tally-firmware-esp32s3.bin` (merged, 4 MB) at 0x0 |
| OTA image | `tally-firmware.bin` | `tally-firmware-esp32s3-ota.bin` (the app) |
| flasher | `flasher/esptool.py` (3.0) + `flasher/espota.py` (MD5 auth) | `flasher/esp32s3/esptool.py` (4.14) + `flasher/esp32s3/espota.py` (SHA-256 auth) |

- The protocol is the same on both: WebSocket `tally.lan:9240`, the USB lines (`TALLY-*`,
  `SET-LUMINANCE`, `PING`, `VERSION?`, `SET-ID`, `SET-WIFI`, `SET-OTA`, `UPDATING`). `VERSION` and
  `JOIN` also name the board (`board=esp8266|esp32s3`, last field); a v3 light without it is an ESP8266.
- The matrix shows the tally number for 3 s at power-on and after a `SET-ID` change (one 5x7 digit
  for 1-9, two 3x5 digits for 10-99, a dash for none: `WsTally/tally_matrix.h`), then red = all 64,
  green = all but the centre 2x2, gray and the blue / orange / white status = the centre 2x2.
- id 0 (nothing assigned) never shows red or green, on either board.
- A USB flash of the merged S3 image clears the S3's NVS (WiFi, OTA password, id): the cambox sends
  them again right after. An OTA update keeps them.
- A hand (WiFi-only) S3 light gets its number by being plugged once into the cambox of that camera,
  or from dev1 with a `SET-ID <n>` line on its USB port.
- Board facts: https://www.waveshare.com/wiki/ESP32-S3-Matrix and its demo archive
  https://files.waveshare.com/wiki/ESP32-S3-Matrix/ESP32-S3-Matrix-Demo.zip (`RGB_Control_PIN 14`,
  `RGB_COUNT 64`, `NEO_GRB`). The pin, colour order and `MATRIX_ROTATION` are per-board constants at
  the top of the sketch: the first delivered board is read back live before any rollout.

- **Tally id = camera number.** The four DIP switches (pins 16 / 14 / 12 / 13) are read at power-on
  and ADDED as 1 / 2 / 3 / 4; the light blinks red that many times. Set them to the camera the
  light sits on.
- The firmware connects to `tally.lan:9240` (issue 1578; both venue routers resolve it to the venue's
  strih: SNV strih-snv, PP strih-pp), path `/`, as a WebSocket client (reconnect every
  5 s, ping every 10 s, given up after 30 s without a word from the relay). Both the name and the port are hard-coded: the server side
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
   An ESP32-S3 light: `tally/esp/build-firmware.sh OUT` builds both boards (it installs the esp32 core
   too), then `python3 OUT/flasher/esp32s3/esptool.py --chip esp32s3 --port /dev/ttyACMn write_flash 0x0
   OUT/tally-firmware-esp32s3.bin`.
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
| `SET-LUMINANCE <16..255>` | any client -> tally | brightness (floor 50 on the matrix), stored in EEPROM 3 s after the last change |
| `LINK rssi=<dBm> [temp=<C>]` | tally -> server (v12) | every 10 s: the light's WiFi signal and, on the S3, its chip temperature; strih-tally keeps it, never relays it |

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
  `flasher/` = esptool.py + pyserial + espota.py) is the ONE artifact of every light (one image set per
  board since issue 1587, see "Two boards").
- **USB-only lines:** `VERSION?` -> `VERSION <v> wifi=set|none id=<n> src=usb|dip ota=set|none` (v4: `board=`;
  v11, issue 1595: `wififp=<8 hex>|-` after `wifi=`, see "Firmware v11" below);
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

## Firmware v11: which WiFi a light holds (issue 1595, owner 13.12.2026)

- `VERSION` carries `wififp=`: the first 8 hex digits of SHA-256 over the raw bytes `ssid TAB password`
  of the stored WiFi (`-` when none), from `WsTally/tally_wifi_fp.h`. It never carries the password.
- The cambox computes the same over its credential and sends `SET-WIFI` when they differ, so a new rig
  WiFi password reaches every light on a cambox USB. A WiFi-only light gets it by being plugged into any
  cambox once.
- Before v16 a light stored ONE WiFi: change the cambox credential at or after the AP switch, never
  before, and plug a WiFi-only light in only after the switch. From v16 it keeps the older ones too (below).
- A `SET-WIFI` while a cambox has the radio off only stores the WiFi; the light joins it when USB goes
  silent.

## Firmware v12: link report, roaming, heat guard (tally#1, tally#2, 15.12.2026)

- **`LINK rssi=<dBm> [temp=<C>]`** to the relay every 10 s (temp on the S3 only). strih-tally shows them
  per light as `rssi_dbm` / `temp_c` in `/api/status` links; a light on a cambox USB with its radio off
  sends none.
- **Roaming** (`WsTally/tally_roam.h`, pure C): when the link is weaker than -70 dBm, at most once a
  minute, the light scans in the background and moves to an AP of the SAME WiFi at least 8 dB stronger
  (`WiFi.begin(ssid, pass, channel, bssid)`), never while it shows program or preview, 10 min after a scan with nothing better; 15 s without a link after a roam it joins any AP of the WiFi again. `[roam]` lines on the USB log. The S3 also joins the
  strongest AP at the start (`WIFI_CONNECT_AP_BY_SIGNAL`, all-channel scan).
- **Heat guard (S3):** the brightness cap follows the chip temperature: 24/255 below 70 C, half from
  70 C, a quarter from 80 C, never under 6/255 (the light never goes dark); back down only 3 C under a step. `[heat]` line per step.

## Firmware v16: several stored WiFi networks (tally#9, 18.12.2026)

- A light stores up to 3 WiFi networks (`WsTally/tally_nets.h`, pure C), most recent first. `SET-WIFI`
  keeps its wire format and puts the network at the FRONT: already the front = no write; stored further
  back = moved to the front; new = inserted, the oldest past 3 dropped. The same SSID with another
  password is another network, so a rig password change keeps BOTH the old and the new one.
- EEPROM: slot 0 = the v2 bytes (magic [1], SSID [2..34], password [35..99]), so a light updated over the
  air keeps its WiFi; slots 1 and 2 = [170..268] and [269..367], the same shape (`EEPROM_SIZE` 368).
- `VERSION` adds `nets=<count>` after `wififp=`; `wififp=` stays the fingerprint of the FRONT network
  (what a cambox sent last), so the cambox side is unchanged.
- Join: the light starts on the front network. No link for 20 s with 2+ networks stored = a failed try:
  it scans in the background and joins the stored network the scan saw with the fewest failed tries,
  then the most recent (`[wifi] ... joining <ssid> (network k of n stored, ...)`). A link clears that
  network's count and logs `[wifi] linked on <ssid> (network k of n stored)`; nothing seen or a failed
  scan = choose among all of them. One network stored = as before (auto-reconnect retries it). Never
  while a cambox holds the radio off, no new scan while USB is active, never at the same time as a roam
  scan. The timer is pure C (`tally_join_step`), host-tested.
- The credential order of v11 relaxes: a light plugged into a cambox with the NEW credential before the AP
  switch keeps the old network as its second one and falls back to it.

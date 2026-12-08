#!/usr/bin/env bash
# Build the tally light firmware (issue 1578) WITHOUT any secret: the WiFi reaches the light over USB
# from its cambox (SET-WIFI), so this binary is safe to build in CI and to ship on every cambox.
# Usage: tally/esp/build-firmware.sh OUT_DIR   (needs arduino-cli on PATH or ARDUINO_CLI)
# Writes OUT_DIR/tally-firmware.bin + OUT_DIR/FIRMWARE_VERSION (the FW_VERSION the binary reports) and
# OUT_DIR/flasher/ (issue 1578 v3): the pinned esp8266 core's own flashers, pure python, so a cambox
# (USB, esptool.py) and a strih (WiFi, espota.py) update a light with no Arduino install:
# flasher/esptool.py + espressif/ + flasher_stub/ (never the core's 14 MB test/), flasher/serial/
# (pyserial; PYTHONPATH=flasher), flasher/espota.py and the two licences. CI uploads OUT_DIR as the
# artifact `tally-firmware`.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="${1:?usage: build-firmware.sh OUT_DIR}"
cli="${ARDUINO_CLI:-arduino-cli}"
CORE="esp8266:esp8266@3.1.2"
CORE_URL="https://arduino.esp8266.com/stable/package_esp8266com_index.json"
LIBS=("WebSockets@2.7.2" "Adafruit NeoPixel@1.15.6")
FQBN="esp8266:esp8266:d1_mini"

ver="$(tr -d '[:space:]' < "$here/FIRMWARE_VERSION")"
src_ver="$(sed -n 's/^#define FW_VERSION \([0-9][0-9]*\).*/\1/p' "$here/WsTally/WsTally.ino")"
[ "$ver" = "$src_ver" ] || { echo "FIRMWARE_VERSION ($ver) != FW_VERSION in WsTally.ino ($src_ver)" >&2; exit 1; }

if [ "${TALLY_SKIP_SETUP:-0}" != 1 ]; then
  "$cli" core update-index --additional-urls "$CORE_URL"
  "$cli" core install "$CORE" --additional-urls "$CORE_URL"
  for lib in "${LIBS[@]}"; do "$cli" lib install "$lib"; done
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/WsTally" "$out"
cp "$here/WsTally/WsTally.ino" "$work/WsTally/"   # never secrets.h: the shipped binary has no WiFi
"$cli" compile --fqbn "$FQBN" --output-dir "$work/build" "$work/WsTally"
cp "$work/build/WsTally.ino.bin" "$out/tally-firmware.bin"
core="$("$cli" config get directories.data)/packages/esp8266/hardware/esp8266/${CORE##*@}/tools"
[ -f "$core/esptool/esptool.py" ] && [ -d "$core/pyserial/serial" ] && [ -f "$core/espota.py" ] \
  || { echo "the esp8266 core's flashers are missing under $core" >&2; exit 1; }
rm -rf "$out/flasher"
mkdir -p "$out/flasher"
cp "$core/esptool/esptool.py" "$core/espota.py" "$out/flasher/"
cp -r "$core/esptool/espressif" "$core/esptool/flasher_stub" "$core/pyserial/serial" "$out/flasher/"
cp "$core/esptool/LICENSE" "$out/flasher/LICENSE.esptool"
cp "$core/pyserial/LICENSE.txt" "$out/flasher/LICENSE.pyserial"
find "$out/flasher" -name __pycache__ -prune -exec rm -rf {} +
printf '%s\n' "$ver" > "$out/FIRMWARE_VERSION"
# grep -c, never -q: -q closes the pipe early, strings dies on SIGPIPE and pipefail turns a hit into a miss
if [ "$(strings "$out/tally-firmware.bin" | grep -c "venue-tally" || true)" != 0 ]; then
  echo "the firmware carries the secrets.h example WiFi: refusing" >&2; exit 1
fi
echo "tally firmware v$ver -> $out/tally-firmware.bin ($(stat -c %s "$out/tally-firmware.bin") bytes)"

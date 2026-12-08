#!/usr/bin/env bash
# Build the tally light firmware (issue 1578) WITHOUT any secret: the WiFi reaches the light over USB
# from its cambox (SET-WIFI), so this binary is safe to build in CI and to ship on every cambox.
# Usage: tally/esp/build-firmware.sh OUT_DIR   (needs arduino-cli on PATH or ARDUINO_CLI)
# Writes OUT_DIR/tally-firmware.bin + OUT_DIR/FIRMWARE_VERSION (the FW_VERSION the binary reports).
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
printf '%s\n' "$ver" > "$out/FIRMWARE_VERSION"
if strings "$out/tally-firmware.bin" | grep -q "venue-tally"; then
  echo "the firmware carries the secrets.h example WiFi: refusing" >&2; exit 1
fi
echo "tally firmware v$ver -> $out/tally-firmware.bin ($(stat -c %s "$out/tally-firmware.bin") bytes)"

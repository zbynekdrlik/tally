#!/usr/bin/env bash
# Build the tally light firmware (issues 1578, 1587) for BOTH boards WITHOUT any secret: the WiFi reaches
# a light over USB from its cambox (SET-WIFI), so these binaries are safe to build in CI and to ship.
set -euo pipefail
# Usage: tally/esp/build-firmware.sh OUT_DIR   (needs arduino-cli on PATH or ARDUINO_CLI)
# One sketch (WsTally/WsTally.ino + tally_matrix.h + tally_wifi_fp.h), two boards (issue 1587, owner 10.12.2026):
#   - esp8266 (Wemos D1 mini + CH340, the ring lights): OUT_DIR/tally-firmware.bin, written at 0x0 over
#     USB and pushed as is over the air;
#   - esp32s3 (the 8x8 matrix lights, native USB): OUT_DIR/tally-firmware-esp32s3.bin (the merged image:
#     bootloader + partitions + boot_app0 + app, written at 0x0 over USB) and
#     OUT_DIR/tally-firmware-esp32s3-ota.bin (the app alone, pushed over the air);
#   - esp32c3 (the ring lights with an ESP32-C3, native USB; tally#2): OUT_DIR/tally-firmware-esp32c3.bin
#     (merged, at 0x0 over USB) and OUT_DIR/tally-firmware-esp32c3-ota.bin (the app, over the air); the
#     esptool 4.14 in flasher/esp32s3/ writes it too.
# Plus OUT_DIR/FIRMWARE_VERSION (the FW_VERSION both report) and OUT_DIR/flasher/, pure python, so a
# cambox (USB) and a strih (WiFi) update a light with no Arduino install:
#   - flasher/: the pinned esp8266 core's own flashers: esptool.py + espressif/ + flasher_stub/ (never the
#     core's 14 MB test/), serial/ (pyserial; PYTHONPATH=flasher), espota.py and the two licences;
#   - flasher/esp32s3/ (issue 1587): esptool 4.14.0 (the esp8266 core's esptool 3.0 knows no production
#     ESP32-S3) + intelhex 2.3.0, both from PyPI and pinned by sha256, the same pyserial, and the
#     esp32 core's espota.py (its ArduinoOTA authenticates with SHA-256, the esp8266 espota with MD5).
# CI uploads OUT_DIR as the artifact `tally-firmware`.
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
out="${1:?usage: build-firmware.sh OUT_DIR}"
cli="${ARDUINO_CLI:-arduino-cli}"
CORE="esp8266:esp8266@3.1.2"
CORE_URL="https://arduino.esp8266.com/stable/package_esp8266com_index.json"
CORE_S3="esp32:esp32@3.3.13"
CORE_S3_URL="https://espressif.github.io/arduino-esp32/package_esp32_index.json"
LIBS=("WebSockets@2.7.2" "Adafruit NeoPixel@1.15.6")
FQBN="esp8266:esp8266:d1_mini"
# hwcdc (the default USB mode) + CDCOnBoot=cdc: `Serial` is the native USB port the cambox talks to;
# the default partition table carries the two OTA app slots
FQBN_S3="esp32:esp32:esp32s3:CDCOnBoot=cdc"
# tally#2: the C3 ring light; FlashMode=dio, the mode its 4 MB flash boots in (read from its own firmware)
FQBN_C3="esp32:esp32:esp32c3:CDCOnBoot=cdc,FlashMode=dio"
ESPTOOL_S3_URL="https://files.pythonhosted.org/packages/source/e/esptool/esptool-4.14.0.tar.gz"
ESPTOOL_S3_SHA256="8432bebf1f1a545186b627bce16cff64cb04edfcdb06401c313020d695e95dec"
INTELHEX_URL="https://files.pythonhosted.org/packages/py2.py3/i/intelhex/intelhex-2.3.0-py2.py3-none-any.whl"
INTELHEX_SHA256="87cc5225657524ec6361354be928adfd56bcf2a3dcc646c40f8f094c39c07db4"

ver="$(tr -d '[:space:]' < "$here/FIRMWARE_VERSION")"
src_ver="$(sed -n 's/^#define FW_VERSION \([0-9][0-9]*\).*/\1/p' "$here/WsTally/WsTally.ino")"
[ "$ver" = "$src_ver" ] || { echo "FIRMWARE_VERSION ($ver) != FW_VERSION in WsTally.ino ($src_ver)" >&2; exit 1; }

if [ "${TALLY_SKIP_SETUP:-0}" != 1 ]; then
  "$cli" core update-index --additional-urls "$CORE_URL,$CORE_S3_URL"
  "$cli" core install "$CORE" --additional-urls "$CORE_URL"
  "$cli" core install "$CORE_S3" --additional-urls "$CORE_S3_URL"
  for lib in "${LIBS[@]}"; do "$cli" lib install "$lib"; done
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/WsTally" "$out"
# never secrets.h: the shipped binaries carry no WiFi
# issue 1595: + tally_wifi_fp.h, the fingerprint of the stored WiFi in VERSION; tally#9: + tally_nets.h
cp "$here/WsTally/WsTally.ino" "$here/WsTally/tally_matrix.h" "$here/WsTally/tally_wifi_fp.h" "$here/WsTally/tally_roam.h" "$here/WsTally/tally_button.h" "$here/WsTally/tally_nets.h" "$work/WsTally/"
"$cli" compile --fqbn "$FQBN" --output-dir "$work/build" "$work/WsTally"
"$cli" compile --fqbn "$FQBN_S3" --output-dir "$work/build-s3" "$work/WsTally"
"$cli" compile --fqbn "$FQBN_C3" --output-dir "$work/build-c3" "$work/WsTally"
cp "$work/build/WsTally.ino.bin" "$out/tally-firmware.bin"
cp "$work/build-s3/WsTally.ino.merged.bin" "$out/tally-firmware-esp32s3.bin"
cp "$work/build-s3/WsTally.ino.bin" "$out/tally-firmware-esp32s3-ota.bin"
cp "$work/build-c3/WsTally.ino.merged.bin" "$out/tally-firmware-esp32c3.bin"
cp "$work/build-c3/WsTally.ino.bin" "$out/tally-firmware-esp32c3-ota.bin"

data="$("$cli" config get directories.data)"
core="$data/packages/esp8266/hardware/esp8266/${CORE##*@}/tools"
core_s3="$data/packages/esp32/hardware/esp32/${CORE_S3##*@}/tools"
[ -f "$core/esptool/esptool.py" ] && [ -d "$core/pyserial/serial" ] && [ -f "$core/espota.py" ] \
  || { echo "the esp8266 core's flashers are missing under $core" >&2; exit 1; }
[ -f "$core_s3/espota.py" ] || { echo "the esp32 core's espota.py is missing under $core_s3" >&2; exit 1; }
rm -rf "$out/flasher"
mkdir -p "$out/flasher/esp32s3"
cp "$core/esptool/esptool.py" "$core/espota.py" "$out/flasher/"
cp -r "$core/esptool/espressif" "$core/esptool/flasher_stub" "$core/pyserial/serial" "$out/flasher/"
cp "$core/esptool/LICENSE" "$out/flasher/LICENSE.esptool"
cp "$core/pyserial/LICENSE.txt" "$out/flasher/LICENSE.pyserial"

# issue 1587: the ESP32-S3 flasher, every download checked against its pinned sha256 before use
fetch_pinned() {
  local url="$1" sha="$2" dest="$3" got
  curl -fsSL --retry 3 -o "$dest" "$url"
  got="$(sha256sum "$dest" | cut -d' ' -f1)"
  [ "$got" = "$sha" ] || { echo "$url: sha256 $got != pinned $sha" >&2; return 1; }
}
fetch_pinned "$ESPTOOL_S3_URL" "$ESPTOOL_S3_SHA256" "$work/esptool.tar.gz"
fetch_pinned "$INTELHEX_URL" "$INTELHEX_SHA256" "$work/intelhex.whl"
mkdir -p "$work/esptool" "$work/intelhex"
tar -xzf "$work/esptool.tar.gz" -C "$work/esptool" --strip-components=1
python3 -I -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' \
  "$work/intelhex.whl" "$work/intelhex"
s3="$out/flasher/esp32s3"
cp -r "$work/esptool/esptool" "$work/intelhex/intelhex" "$core/pyserial/serial" "$s3/"
cp "$work/esptool/esptool.py" "$core_s3/espota.py" "$s3/"
cp "$work/esptool/LICENSE" "$s3/LICENSE.esptool"
cp "$work/intelhex/intelhex-2.3.0.dist-info/LICENSE.txt" "$s3/LICENSE.intelhex"
cp "$core/pyserial/LICENSE.txt" "$s3/LICENSE.pyserial"
rm -f "$s3/intelhex/test.py" "$s3/intelhex/bench.py"
find "$out/flasher" -name __pycache__ -prune -exec rm -rf {} +
printf '%s\n' "$ver" > "$out/FIRMWARE_VERSION"
# grep -c, never -q: -q closes the pipe early, strings dies on SIGPIPE and pipefail turns a hit into a miss
for bin in tally-firmware.bin tally-firmware-esp32s3.bin tally-firmware-esp32s3-ota.bin \
           tally-firmware-esp32c3.bin tally-firmware-esp32c3-ota.bin; do
  if [ "$(strings "$out/$bin" | grep -c "venue-tally" || true)" != 0 ]; then
    echo "$bin carries the secrets.h example WiFi: refusing" >&2; exit 1
  fi
  echo "tally firmware v$ver -> $out/$bin ($(stat -c %s "$out/$bin") bytes)"
done

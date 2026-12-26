#!/usr/bin/env bash
# Package one tally release (camera-box#1599: camera-box installs a PINNED tally release on the rig).
# Usage: scripts/package-release.sh FIRMWARE_DIR OUT_DIR
#   FIRMWARE_DIR = the output of tally/esp/build-firmware.sh (the five images, FIRMWARE_VERSION, flasher/)
# Writes into OUT_DIR, for the version in ./VERSION (vX.Y.Z):
#   tally-firmware-vX.Y.Z.tar.gz  the whole firmware dir as tally-firmware/ (what camera-box's
#                                 scripts/lib/tally-firmware.sh installs: images + FIRMWARE_VERSION + flasher/)
#   tally-firmware.bin, tally-firmware-esp32s3.bin, tally-firmware-esp32s3-ota.bin,
#   tally-firmware-esp32c3.bin, tally-firmware-esp32c3-ota.bin  the images alone (tally#2: + the C3)
#   tally-service-vX.Y.Z.tar.gz   the service files under their repo paths (scripts/, systemd/)
#   SHA256SUMS                    sha256 of every file above
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fw="${1:?usage: package-release.sh FIRMWARE_DIR OUT_DIR}"
out="${2:?usage: package-release.sh FIRMWARE_DIR OUT_DIR}"
IMAGES=(tally-firmware.bin tally-firmware-esp32s3.bin tally-firmware-esp32s3-ota.bin
  tally-firmware-esp32c3.bin tally-firmware-esp32c3-ota.bin)
SERVICE_FILES=(scripts/strih_tally.py scripts/strih_tally_decision.py scripts/rig_contract.py scripts/cambox_tally.py
  scripts/tally-set-id-of.py systemd/strih-tally.service.in systemd/strih-tally-mdns.service
  systemd/cambox-tally.service)

ver="v$(tr -d '[:space:]' < "$here/VERSION")"
[[ "$ver" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "VERSION is not X.Y.Z: $ver" >&2; exit 1; }
for f in "${IMAGES[@]}" FIRMWARE_VERSION flasher/esptool.py flasher/espota.py flasher/esp32s3/esptool.py \
         flasher/esp32s3/espota.py; do
  [ -s "$fw/$f" ] || { echo "firmware dir $fw lacks $f" >&2; exit 1; }
done
[ "$(tr -d '[:space:]' < "$fw/FIRMWARE_VERSION")" = "$(tr -d '[:space:]' < "$here/tally/esp/FIRMWARE_VERSION")" ] \
  || { echo "firmware dir FIRMWARE_VERSION differs from tally/esp/FIRMWARE_VERSION" >&2; exit 1; }
for f in "${SERVICE_FILES[@]}"; do
  [ -s "$here/$f" ] || { echo "missing service file $f" >&2; exit 1; }
done

mkdir -p "$out"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
cp -r "$fw" "$stage/tally-firmware"
# reproducible archives: fixed owner, mode, order and mtime
tar_opts=(--sort=name --owner=0 --group=0 --numeric-owner '--mode=u+rw,go+r,go-w' --mtime=@0)
tar "${tar_opts[@]}" -C "$stage" -czf "$out/tally-firmware-$ver.tar.gz" tally-firmware
# the services report the number of their release (tally#21): rig_contract.RELEASE, "dev" in a checkout
( cd "$here" && cp --parents "${SERVICE_FILES[@]}" "$stage" )
sed -i "s/^RELEASE = \"dev\"/RELEASE = \"${ver#v}\"/" "$stage/scripts/rig_contract.py"
grep -q "^RELEASE = \"${ver#v}\"" "$stage/scripts/rig_contract.py" || { echo "rig_contract.py took no RELEASE" >&2; exit 1; }
tar "${tar_opts[@]}" -C "$stage" -czf "$out/tally-service-$ver.tar.gz" "${SERVICE_FILES[@]}"
for f in "${IMAGES[@]}"; do cp "$fw/$f" "$out/$f"; done
( cd "$out" && sha256sum "tally-firmware-$ver.tar.gz" "tally-service-$ver.tar.gz" "${IMAGES[@]}" > SHA256SUMS )
echo "tally $ver packaged in $out:"
cat "$out/SHA256SUMS"

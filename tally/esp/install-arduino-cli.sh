#!/usr/bin/env bash
# Install the pinned arduino-cli the firmware build uses (moved from camera-box's
# scripts/lib/tally-firmware.sh --install-arduino-cli, camera-box#1599): the tarball's sha256 is
# proved before extraction.
# Usage: tally/esp/install-arduino-cli.sh DIR   -> DIR/arduino-cli
set -euo pipefail
ACLI_VERSION="1.6.0"
ACLI_SHA256="321ee249f44c78053234fec0f36101092bc6021bf24939e15e0cc2449c5ed250"
dir="${1:?usage: install-arduino-cli.sh DIR}"
tgz="arduino-cli_${ACLI_VERSION}_Linux_64bit.tar.gz"
url="https://github.com/arduino/arduino-cli/releases/download/v${ACLI_VERSION}/$tgz"
mkdir -p "$dir"
curl -fsSL --retry 3 -o "$dir/$tgz" "$url"
got="$(sha256sum "$dir/$tgz" | cut -d' ' -f1)"
[ "$got" = "$ACLI_SHA256" ] || { echo "arduino-cli $tgz sha256 $got != pinned $ACLI_SHA256" >&2; exit 1; }
tar -xzf "$dir/$tgz" -C "$dir" arduino-cli
rm -f "$dir/$tgz"
"$dir/arduino-cli" version

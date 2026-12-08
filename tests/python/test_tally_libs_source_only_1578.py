"""issue 1578: the tally libs are SOURCE-ONLY. Sourcing one must not change the caller's shell
options: a top-level `set -euo pipefail` leaked errexit into scripts/lib/strih-provision.sh (it
sources strih-tally.sh -> tally-firmware.sh), so every `out=$(f)` of a failing function killed the
caller (four strih_provision_pure_functions tests on 8.12.2026)."""
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("lib", [
    "scripts/lib/tally-firmware.sh",
    "scripts/lib/cambox-tally.sh",
    "scripts/lib/strih-tally.sh",
    "scripts/lib/strih-provision.sh",
])
def test_sourcing_keeps_the_callers_shell_options(lib):
    out = subprocess.run(
        ["bash", "-c", 'set -u; before=$-; . "$1"; printf "%s %s" "$before" "$-"', "_", str(REPO / lib)],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    assert len(out) == 2, out
    before, after = out
    assert "e" not in after, f"{lib} turned errexit on in the caller ({before} -> {after})"
    assert sorted(before) == sorted(after), f"{lib} changed the caller's options ({before} -> {after})"

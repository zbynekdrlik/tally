"""issue 3 (camera-box#1599): CI builds the firmware with the pinned arduino-cli and publishes it as a release."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
CI = (REPO / ".github/workflows/ci.yml").read_text()


def _job(name):
    job = CI[CI.index(f"\n  {name}:\n"):]
    nxt = re.search(r"\n  [a-z][a-z0-9-]*:\n", job[1:])
    return job[: nxt.start() + 1] if nxt else job


def test_the_firmware_job_builds_with_the_pinned_cli_and_uploads_the_artifact():
    job = _job("tally-firmware")
    assert "tally/esp/install-arduino-cli.sh" in job and "tally/esp/build-firmware.sh" in job
    assert "name: tally-firmware" in job and "if-no-files-found: error" in job


def test_the_release_runs_on_main_only_after_every_check():
    job = _job("release")
    assert "github.ref == 'refs/heads/main'" in job
    assert "needs: [python-tests, shellcheck, tally-firmware]" in job
    assert "scripts/package-release.sh" in job and "gh release create" in job
    assert "already exists" in job  # a release is never overwritten


def test_no_step_hides_a_failure():
    assert "continue-on-error" not in CI


def test_the_cli_pin_is_a_sha256_checked_download():
    s = (REPO / "tally/esp/install-arduino-cli.sh").read_text()
    assert re.search(r'ACLI_SHA256="[0-9a-f]{64}"', s) and "sha256sum" in s
    assert s.index("set -euo pipefail") < s.index("curl")

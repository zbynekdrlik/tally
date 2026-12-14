"""issue 1578 v3, cambox side: setup-device [tally-usb] installs the firmware + the credential,
the unit loads it, verify-device (be) grades both."""
import os
import stat
import subprocess
from pathlib import Path

from test_tally_firmware_lib_1578 import _artifact

REPO = Path(__file__).resolve().parent.parent.parent
LIB = REPO / "scripts/lib/cambox-tally.sh"
UNIT = REPO / "systemd/cambox-tally.service"


def _bash(script, *args, env=None):
    e = dict(os.environ)
    for k in ("CAMBOX_TALLY_WIFI_SSID", "CAMBOX_TALLY_WIFI_PASSWORD", "CAMBOX_TALLY_WIFI_OTA", "TALLY_FIRMWARE_DIR"):
        e.pop(k, None)
    e.update(env or {})
    return subprocess.run(["bash", "-c", 'set -euo pipefail; . "$1"; shift; ' + script, "h", str(LIB), *args],
                          capture_output=True, text=True, env=e)


def test_firmware_install_writes_the_conf_then_the_artifact(tmp_path):
    root = tmp_path / "root"
    a = _artifact(tmp_path / "a")
    r = _bash('cambox_tally_firmware_install repo main "" "$1"', str(root),
              env={"TALLY_FIRMWARE_DIR": str(a), "CAMBOX_TALLY_WIFI_OTA": "o-t-a"})
    assert r.returncode == 0, r.stderr
    conf = root / "etc/camera-box/tally-wifi.conf"
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600
    assert conf.read_text() == "OTA=o-t-a\n"
    assert "o-t-a" not in r.stdout + r.stderr
    assert (root / "usr/local/lib/camera-box/tally/FIRMWARE_VERSION").read_text().strip() == "3"
    assert "tally firmware v3" in r.stdout


def test_no_artifact_is_a_warning_and_the_conf_still_exists(tmp_path):
    root = tmp_path / "root"
    empty = tmp_path / "empty"
    empty.mkdir()
    r = _bash('cambox_tally_firmware_install repo main "" "$1" || echo "RC=$?"', str(root),
              env={"TALLY_FIRMWARE_DIR": str(empty)})
    assert "RC=2" in r.stdout and "WARNING" in r.stderr
    conf = root / "etc/camera-box/tally-wifi.conf"
    assert conf.is_file() and conf.read_text() == ""  # LoadCredential= needs the file
    assert not (root / "usr/local/lib/camera-box/tally").exists()


GOOD = ("SHA cafe\nENABLED enabled\nACTIVE active\nFWVER 3\nFWBIN 439184\nFWS3 ok\nFLASHER ok\nCONF 600:root\n")


def test_verdict_grades_the_firmware_only_when_asked():
    v = lambda block, *a: _bash('cambox_tally_verdict "$@"', block, "cafe", *a).stdout.strip()
    assert v(GOOD, "3") == "ok"
    assert v(GOOD) == "ok"
    assert v(GOOD.replace("FWVER 3", "FWVER 2"), "3") == "tally firmware v2 installed, this checkout builds v3"
    assert "want 600:root" in v(GOOD.replace("CONF 600:root", "CONF 644:root"), "3")
    assert "flashers" in v(GOOD.replace("FLASHER ok", "FLASHER missing"), "3")
    assert v(GOOD.replace("FWVER 3", "FWVER none")) == "ok"  # the 2-argument call ignores it
    assert "is-active" in v(GOOD.replace("ACTIVE active", "ACTIVE failed"), "3")


def test_gather_snippet_keeps_the_service_lines_first_then_the_firmware():
    snip = _bash("cambox_tally_gather_snippet").stdout
    assert snip.index('"SHA ') < snip.index('"ACTIVE ') < snip.index('"FWVER ') < snip.index('"CONF ')


def test_unit_loads_the_credential():
    unit = UNIT.read_text()
    assert "LoadCredential=tally-wifi:/etc/camera-box/tally-wifi.conf" in unit
    src = (REPO / "scripts/cambox_tally.py").read_text()
    assert 'os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "tally-wifi")' in src


def test_setup_and_verify_wire_it():
    setup = (REPO / "scripts/setup-device.sh").read_text()
    verify = (REPO / "scripts/verify-device.sh").read_text()
    call = setup.index('cambox_tally_firmware_install "$GITHUB_REPO" "$CI_BRANCH" "$CI_RUN_ID_ARG" || tfrc=$?')
    assert setup.index('cambox_tally_install "$HERE" || fail') < call < setup.index("# STEP 18")
    assert '[ "$tfrc" = 0 ] || [ "$tfrc" = 2 ] || fail' in setup
    assert 'TALLY_FW_WANT="$(tr -d \'[:space:]\' < "$HERE/../tally/esp/FIRMWARE_VERSION")"' in verify
    assert 'cambox_tally_verdict "$TALLY_BLOCK" "$TALLY_WANT" "$TALLY_FW_WANT"' in verify

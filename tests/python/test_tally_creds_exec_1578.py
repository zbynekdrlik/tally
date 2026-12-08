"""issue 1578: tally-creds-exec.sh hands the tally WiFi + a derived OTA password to the deploy in env."""
import hashlib
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "tally-creds-exec.sh"


def _run(env, *cmd):
    return subprocess.run([str(SCRIPT), *cmd], env={"PATH": "/usr/bin:/bin", **env},
                          capture_output=True, text=True)


def test_exports_wifi_and_the_derived_ota_and_drops_the_raw_vars():
    r = _run({"TS": "rig net", "TP": "pa ss$"}, "bash", "-c",
             'printf "%s\\n%s\\n%s\\n%s\\n" "$CAMBOX_TALLY_WIFI_SSID" "$CAMBOX_TALLY_WIFI_PASSWORD" '
             '"$CAMBOX_TALLY_WIFI_OTA" "${TS-unset}${TP-unset}"')
    assert r.returncode == 0, r.stderr
    ssid, pw, ota, raw = r.stdout.splitlines()
    assert (ssid, pw, raw) == ("rig net", "pa ss$", "unsetunset")
    assert ota == hashlib.sha256(b"tally-ota|pa ss$").hexdigest()[:24]


def test_refuses_without_the_vault_vars_and_runs_nothing(tmp_path):
    marker = tmp_path / "ran"
    r = _run({"TS": "x"}, "touch", str(marker))
    assert r.returncode != 0 and "TP" in r.stderr and not marker.exists()

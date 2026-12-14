"""issue 1578 v3: scripts/lib/tally-firmware.sh -- fetch, install, the secrets file, the grade."""
import os
import stat
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
LIB = REPO / "scripts/lib/tally-firmware.sh"


def _bash(script, *args, env=None):
    e = dict(os.environ)
    for k in ("CAMBOX_TALLY_WIFI_SSID", "CAMBOX_TALLY_WIFI_PASSWORD", "CAMBOX_TALLY_WIFI_OTA", "TALLY_FIRMWARE_DIR"):
        e.pop(k, None)
    e.update(env or {})
    return subprocess.run(["bash", "-c", 'set -euo pipefail; . "$1"; shift; ' + script, "h", str(LIB), *args],
                          capture_output=True, text=True, env=e)


def _artifact(d, ver="3"):
    d.mkdir(parents=True)
    (d / "tally-firmware.bin").write_bytes(b"\xe9" + b"x" * 100)
    # issue 1587: the ESP32-S3 images (merged for USB, the app for OTA) and their flasher
    (d / "tally-firmware-esp32s3.bin").write_bytes(b"\xe9" + b"s" * 100)
    (d / "tally-firmware-esp32s3-ota.bin").write_bytes(b"\xe9" + b"o" * 100)
    (d / "FIRMWARE_VERSION").write_text(ver + "\n")
    fl = d / "flasher"
    for sub in ("serial", "espressif", "flasher_stub", "esp32s3/esptool", "esp32s3/intelhex", "esp32s3/serial"):
        (fl / sub).mkdir(parents=True)
    for f in ("esptool.py", "espota.py", "serial/__init__.py", "esp32s3/esptool.py", "esp32s3/esptool/__init__.py",
              "esp32s3/intelhex/__init__.py", "esp32s3/serial/__init__.py", "esp32s3/espota.py"):
        (fl / f).write_text("# stub\n")
    return d


def test_src_ok_names_what_is_missing(tmp_path):
    a = _artifact(tmp_path / "a")
    assert _bash('tally_fw_src_ok "$1"', str(a)).returncode == 0
    (a / "flasher/espota.py").unlink()
    r = _bash('tally_fw_src_ok "$1"', str(a))
    assert r.returncode == 1 and "espota.py missing" in r.stdout
    b = _artifact(tmp_path / "b", ver="x3")
    assert "not a number" in _bash('tally_fw_src_ok "$1"', str(b)).stdout


def test_fetch_takes_a_staged_dir_and_refuses_an_incomplete_one(tmp_path):
    a = _artifact(tmp_path / "a")
    dest = tmp_path / "dest"
    r = _bash('tally_fw_fetch "$1" repo main', str(dest), env={"TALLY_FIRMWARE_DIR": str(a)})
    assert r.returncode == 0, r.stderr
    assert (dest / "flasher/esptool.py").is_file()
    (a / "tally-firmware.bin").write_bytes(b"")
    r = _bash('tally_fw_fetch "$1" repo main', str(tmp_path / "d2"), env={"TALLY_FIRMWARE_DIR": str(a)})
    assert r.returncode != 0 and "tally-firmware.bin missing or empty" in r.stderr


def test_install_swaps_the_whole_dir_with_readable_modes(tmp_path):
    root = tmp_path / "root"
    old = root / "usr/local/lib/camera-box/tally"
    old.mkdir(parents=True)
    (old / "stale.bin").write_text("old")
    a = _artifact(tmp_path / "a")
    os.chmod(a / "flasher/esptool.py", 0o600)
    r = _bash('tally_fw_install "$1" "$2"', str(a), str(root))
    assert r.returncode == 0, r.stderr
    assert not (old / "stale.bin").exists()
    assert (old / "FIRMWARE_VERSION").read_text().strip() == "3"
    assert stat.S_IMODE((old / "flasher/esptool.py").stat().st_mode) == 0o644
    assert stat.S_IMODE((old / "flasher/serial").stat().st_mode) == 0o755
    assert not list(old.parent.glob("tally.*"))


def test_conf_is_created_empty_then_filled_then_kept(tmp_path):
    conf = tmp_path / "etc/camera-box/tally-wifi.conf"
    r = _bash('tally_fw_conf_write "$1"', str(tmp_path))
    assert r.returncode == 0, r.stderr
    assert conf.read_text() == ""
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600
    secret = "pa ss=wörd$`x"
    env = {"CAMBOX_TALLY_WIFI_SSID": "venue", "CAMBOX_TALLY_WIFI_PASSWORD": secret}
    r = _bash('tally_fw_conf_write "$1"', str(tmp_path), env=env)
    assert r.returncode == 0, r.stderr
    assert secret not in r.stdout + r.stderr and "venue" not in r.stdout + r.stderr
    assert conf.read_text() == "SSID=venue\nPASSWORD=%s\n" % secret
    # the strih passes only the OTA password: the WiFi lines stay
    r = _bash('tally_fw_conf_write "$1"', str(tmp_path), env={"CAMBOX_TALLY_WIFI_OTA": "otapw"})
    assert conf.read_text() == "SSID=venue\nPASSWORD=%s\nOTA=otapw\n" % secret
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600
    # nothing in the env: kept as is
    r = _bash('tally_fw_conf_write "$1"', str(tmp_path))
    assert "kept" in r.stdout and conf.read_text().endswith("OTA=otapw\n")


def test_conf_refuses_a_value_with_a_tab_or_line_break(tmp_path):
    for bad in ("a\tb", "a\nOTA=x", "a\rb"):
        r = _bash('tally_fw_conf_write "$1"', str(tmp_path), env={"CAMBOX_TALLY_WIFI_PASSWORD": bad})
        assert r.returncode != 0 and "refused" in r.stderr
    assert not (tmp_path / "etc/camera-box/tally-wifi.conf").exists()


def test_the_grade_reads_a_real_install_through_the_snippet(tmp_path):
    root = tmp_path / "r"
    a = _artifact(tmp_path / "a")
    assert _bash('tally_fw_install "$1" "$2"', str(a), str(root)).returncode == 0
    assert _bash('tally_fw_conf_write "$1"', str(root)).returncode == 0
    script = ('TALLY_FW_DIR="$1$TALLY_FW_DIR"; TALLY_FW_CONF="$1$TALLY_FW_CONF"; '
              'b="$(bash -c "$(tally_fw_gather_snippet)")"; printf "%s\\n" "$b"; tally_fw_verdict "$b" "$2"')
    r = _bash(script, str(root), "3")
    lines = r.stdout.splitlines()
    assert "FWVER 3" in lines and "FLASHER ok" in lines and "FWS3 ok" in lines
    owner = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    assert "CONF 600:%s" % owner in lines
    # the conf belongs to root on a box; here the test user, so the last row names the owner
    assert lines[-1] == ("ok" if owner == "root" else "%s is '600:%s', want 600:root" % (root / "etc/camera-box/tally-wifi.conf", owner))
    assert "this checkout builds v4" in _bash(script, str(root), "4").stdout.splitlines()[-1]


def test_verdict_rows():
    good = "FWVER 3\nFWBIN 438000\nFWS3 ok\nFLASHER ok\nCONF 600:root"

    def v(b, want="3"):
        return _bash('tally_fw_verdict "$1" "$2"', b, want).stdout.strip()
    assert v(good) == "ok"
    assert "no tally firmware" in v("FWVER none\nFWBIN none\nFLASHER missing\nCONF none")
    assert "v3 installed, this checkout builds v4" in v(good, "4")
    assert "missing or empty" in v(good.replace("FWBIN 438000", "FWBIN 0"))
    assert "flashers" in v(good.replace("FLASHER ok", "FLASHER missing"))
    assert "want 600:root" in v(good.replace("CONF 600:root", "CONF 644:root"))
    assert "want 600:root" in v(good.replace("CONF 600:root", "CONF none"))


def test_ci_builds_and_uploads_the_artifact_with_the_pinned_cli():
    ci = (REPO / ".github/workflows/ci.yml").read_text()
    job = ci[ci.index("\n  tally-firmware:\n"):]
    job = job[:job.index("\n  windows-probe:")]
    assert "bash scripts/lib/tally-firmware.sh --install-arduino-cli" in job
    assert "tally/esp/build-firmware.sh" in job
    assert "name: tally-firmware" in job and "if-no-files-found: error" in job
    assert "continue-on-error" not in job
    notify = ci[ci.index("\n  notify-on-failure:"):]
    assert "tally-firmware" in notify.split("needs:", 1)[1].split("\n", 1)[0]
    lib = LIB.read_text()
    assert 'TALLY_FW_ACLI_SHA256="' in lib and "sha256sum" in lib

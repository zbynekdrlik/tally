"""issue 1578 v3: scripts/cambox-tally-deploy.sh + its remote program on the issue-1407 fake
read-only box -- ONE rw window, the verified close, the service started only after it, the secrets
on stdin only."""
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import ro_window_fakes_1407 as fk
from test_tally_firmware_lib_1578 import _artifact

REPO = Path(__file__).resolve().parent.parent.parent
LIB = REPO / "scripts/lib/cambox-tally.sh"
CLI = REPO / "scripts/cambox-tally-deploy.sh"
EXTRA_TOOLS = ("find", "mkdir", "python3", "stat", "hostname", "cut", "tar")
SECRETS = {"CAMBOX_TALLY_WIFI_SSID": "ven ue'ssid", "CAMBOX_TALLY_WIFI_PASSWORD": "p$w`d\"x",
           "CAMBOX_TALLY_WIFI_OTA": "ota-secret-of-the-test"}


def _box(tmp_path):
    box = fk.make_box(tmp_path)
    for t in EXTRA_TOOLS:
        (box["stub"] / t).symlink_to(shutil.which(t, path="/usr/bin:/bin"))
    return box


def _stage(tmp_path):
    st = tmp_path / "stage"
    st.mkdir()
    shutil.copy(REPO / "scripts/cambox_tally.py", st / "cambox_tally.py")
    shutil.copy(REPO / "systemd/cambox-tally.service", st / "cambox-tally.service")
    _artifact(st / "fw")
    return st


def _program(stage, env=None):
    e = {k: v for k, v in os.environ.items() if not k.startswith("CAMBOX_TALLY_WIFI_")}
    e.update(env or {})
    r = subprocess.run(["bash", "-c", 'set -euo pipefail; . "$1"; cambox_tally_live_program "$2"', "h",
                       str(LIB), str(stage)], capture_output=True, text=True, env=e)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_program_installs_inside_one_window_and_starts_after_the_close(tmp_path):
    box = _box(tmp_path)
    root = tmp_path / "root"
    text = _program(_stage(tmp_path), SECRETS)
    r = fk.run_text(box, text, strict="set -euo pipefail", CAMBOX_TALLY_ROOT=str(root))
    assert r.returncode == 0, r.stdout + r.stderr
    assert "tally firmware v3 installed" in r.stdout
    lines = fk.log(box)
    stop = fk.index(lines, "systemctl stop cambox-tally")
    rw = fk.index(lines, "mount -o remount,rw")
    enable = fk.index(lines, "systemctl enable cambox-tally")
    ro = fk.index(lines, "mount -o remount,ro")
    start = fk.index(lines, "systemctl start cambox-tally")
    assert stop < rw < enable < ro < start
    assert lines[enable].endswith("root=rw") and fk.root(box) == "ro"
    assert fk.starts_on_rw(lines) == []
    assert (root / "usr/local/sbin/cambox-tally").read_bytes() == (REPO / "scripts/cambox_tally.py").read_bytes()
    assert (root / "usr/local/lib/camera-box/tally/flasher/esptool.py").is_file()
    conf = root / "etc/camera-box/tally-wifi.conf"
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600
    assert conf.read_text() == "SSID=ven ue'ssid\nPASSWORD=p$w`d\"x\nOTA=ota-secret-of-the-test\n"
    for v in SECRETS.values():
        assert v not in r.stdout + r.stderr


def test_a_first_install_on_a_camera_without_the_unit_installs_and_starts(tmp_path):
    # 11.12.2026 live: `--apply --box cam1` on a cambox that never had cambox-tally failed at once,
    # "Failed to stop cambox-tally.service: Unit cambox-tally.service not loaded." A first install
    # has nothing to stop: it must install inside the window and start after the close.
    box = _box(tmp_path)
    root = tmp_path / "root"
    text = _program(_stage(tmp_path), SECRETS)
    r = fk.run_text(box, text, strict="set -euo pipefail", CAMBOX_TALLY_ROOT=str(root),
                    FAKE_NOT_LOADED_UNITS="cambox-tally")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "tally firmware v3 installed" in r.stdout
    lines = fk.log(box)
    rw = fk.index(lines, "mount -o remount,rw")
    enable = fk.index(lines, "systemctl enable cambox-tally")
    ro = fk.index(lines, "mount -o remount,ro")
    start = fk.index(lines, "systemctl start cambox-tally")
    assert rw < enable < ro < start
    assert fk.root(box) == "ro" and fk.starts_on_rw(lines) == []
    assert (root / "usr/local/sbin/cambox-tally").is_file()


def test_a_first_install_whose_rw_remount_is_refused_starts_no_unit_it_never_had(tmp_path):
    box = _box(tmp_path)
    text = _program(_stage(tmp_path))
    r = fk.run_text(box, text, strict="set -euo pipefail", CAMBOX_TALLY_ROOT=str(tmp_path / "root"),
                    FAKE_NOT_LOADED_UNITS="cambox-tally", FAKE_RW_FAIL="1")
    assert r.returncode == 1
    assert "the rw remount was refused; nothing was changed" in r.stderr
    assert fk.starts(fk.log(box)) == []


def test_a_busy_root_fails_by_name_and_starts_nothing(tmp_path):
    box = _box(tmp_path)
    text = _program(_stage(tmp_path))
    r = fk.run_text(box, text, strict="set -euo pipefail", CAMBOX_TALLY_ROOT=str(tmp_path / "root"),
                    FAKE_RO_FAIL="1")
    assert r.returncode == 1
    assert "root is NOT read-only" in r.stderr and "cambox-tally was NOT started" in r.stderr
    assert fk.starts(fk.log(box)) == []


def test_a_failed_install_still_closes_the_window_and_says_so(tmp_path):
    box = _box(tmp_path)
    st = _stage(tmp_path)
    (st / "fw/flasher/espota.py").unlink()
    r = fk.run_text(box, _program(st), strict="set -euo pipefail", CAMBOX_TALLY_ROOT=str(tmp_path / "root"))
    assert r.returncode == 1 and "the install failed" in r.stderr and "espota.py missing" in r.stderr
    assert fk.root(box) == "ro" and fk.starts_on_rw(fk.log(box)) == []


def test_unset_secrets_keep_the_cameras_values(tmp_path):
    text = _program(_stage(tmp_path), {"CAMBOX_TALLY_WIFI_OTA": "new"})
    assert "unset CAMBOX_TALLY_WIFI_SSID" in text and "export CAMBOX_TALLY_WIFI_OTA=new" in text
    box = _box(tmp_path)
    root = tmp_path / "root"
    conf = root / "etc/camera-box/tally-wifi.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("SSID=keep\nOTA=old\n")
    r = fk.run_text(box, text, strict="set -euo pipefail", CAMBOX_TALLY_ROOT=str(root))
    assert r.returncode == 0, r.stderr
    assert conf.read_text() == "SSID=keep\nOTA=new\n"


FAKE_SSHPASS = r'''#!__PY__
import os, subprocess, sys
a = sys.argv[1:]
i = a.index("ssh") + 1
while a[i].startswith("-"):
    i += 2 if a[i] == "-o" else 1
host, rest = a[i], a[i + 1:]
open(os.environ["FAKE_SSH_LOG"], "a").write(" ".join(sys.argv[1:]) + "\n")
env = {"PATH": os.environ["BOX_PATH"], "FAKE_STATE": os.environ["FAKE_STATE"], "HOME": os.environ["FAKE_STATE"],
       "CAMBOX_TALLY_ROOT": os.environ["CAMBOX_TALLY_ROOT"]}
if rest == ["bash", "-s"]:
    sys.exit(subprocess.run(["/bin/bash", "-s"], env=env).returncode)
cmd = " ".join(rest)
for d in ("/usr/local/", "/etc/camera-box/"):  # the read-back reads the box's own paths
    cmd = cmd.replace(d, os.environ["CAMBOX_TALLY_ROOT"] + d)
sys.exit(subprocess.run(["/bin/bash", "-c", cmd], env=env).returncode)
'''


def _cli(tmp_path, *args, secrets=None):
    box = _box(tmp_path)
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    (fakebin / "sshpass").write_text(FAKE_SSHPASS.replace("__PY__", sys.executable))
    (fakebin / "sshpass").chmod(0o755)
    fw = _artifact(tmp_path / "artifact")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CAMBOX_TALLY_WIFI_")}
    env.update(secrets or {})
    env.update({"PATH": f"{fakebin}:{os.environ['PATH']}", "TALLY_FIRMWARE_DIR": str(fw),
                "BOX_PATH": str(box["stub"]), "FAKE_STATE": str(box["state"]),
                "CAMBOX_TALLY_ROOT": str(tmp_path / "root"), "FAKE_SSH_LOG": str(tmp_path / "ssh.log"),
                "TMPDIR": str(tmp_path)})
    r = subprocess.run(["bash", str(CLI), *args], capture_output=True, text=True, env=env, timeout=120)
    return r, box


def test_cli_plan_touches_nothing_and_names_only_the_keys(tmp_path):
    r, box = _cli(tmp_path, "--plan", "--box", "cam3", "--ip", "192.0.2.5", secrets=SECRETS)
    assert r.returncode == 0, r.stderr
    assert "tally firmware v3" in r.stdout and "credential keys set here: SSID,PASSWORD,OTA" in r.stdout
    assert fk.log(box) == [] and not (tmp_path / "ssh.log").exists()
    for v in SECRETS.values():
        assert v not in r.stdout + r.stderr


def test_cli_apply_installs_reads_back_and_never_puts_a_secret_on_argv(tmp_path):
    r, box = _cli(tmp_path, "--apply", "--box", "cam3", "--ip", "192.0.2.5", secrets=SECRETS)
    # the read-back's CONF row reads the conf's real owner (this test's user, not root)
    assert "read-back FAILS" in r.stderr and "want 600:root" in r.stderr, r.stdout + r.stderr
    assert fk.root(box) == "ro" and fk.starts_on_rw(fk.log(box)) == []
    assert (tmp_path / "root/usr/local/lib/camera-box/tally/FIRMWARE_VERSION").is_file()
    argv = (tmp_path / "ssh.log").read_text()
    assert "bash -s" in argv
    for v in SECRETS.values():
        assert v not in argv and v not in r.stdout + r.stderr
    assert "/usr/local/sbin/cambox-tally is not installed" not in r.stderr  # every other row read ok


def test_cli_refuses_without_an_artifact(tmp_path):
    box = _box(tmp_path)
    empty = tmp_path / "e"
    empty.mkdir()
    env = dict(os.environ, TALLY_FIRMWARE_DIR=str(empty), TMPDIR=str(tmp_path))
    r = subprocess.run(["bash", str(CLI), "--plan", "--box", "cam3", "--ip", "192.0.2.5"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 2 and "could not be staged" in r.stderr
    assert fk.log(box) == []

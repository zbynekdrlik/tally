"""issue 3 (camera-box#1599): scripts/package-release.sh packs the release camera-box pins."""
import hashlib
import subprocess
import sys
import tarfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
PKG = REPO / "scripts" / "package-release.sh"
IMAGES = ("tally-firmware.bin", "tally-firmware-esp32s3.bin", "tally-firmware-esp32s3-ota.bin",
          "tally-firmware-esp32c3.bin", "tally-firmware-esp32c3-ota.bin")  # tally#2: + the C3
VER = "v" + (REPO / "VERSION").read_text().strip()


def _fw(tmp_path):
    fw = tmp_path / "fw"
    for f in IMAGES + ("flasher/esptool.py", "flasher/espota.py", "flasher/esp32s3/esptool.py",
                       "flasher/esp32s3/espota.py", "flasher/serial/__init__.py"):
        (fw / f).parent.mkdir(parents=True, exist_ok=True)
        (fw / f).write_bytes(b"\xe9" + f.encode())
    (fw / "FIRMWARE_VERSION").write_text((REPO / "tally/esp/FIRMWARE_VERSION").read_text())
    return fw


def _run(fw, out):
    return subprocess.run(["bash", str(PKG), str(fw), str(out)], capture_output=True, text=True)


def test_the_release_carries_the_firmware_dir_the_images_the_service_and_their_sums(tmp_path):
    fw, out = _fw(tmp_path), tmp_path / "out"
    r = _run(fw, out)
    assert r.returncode == 0, r.stdout + r.stderr
    names = {p.name for p in out.iterdir()}
    assert names == {f"tally-firmware-{VER}.tar.gz", f"tally-service-{VER}.tar.gz", "SHA256SUMS", *IMAGES}
    with tarfile.open(out / f"tally-firmware-{VER}.tar.gz") as t:
        members = set(t.getnames())
        assert {f"tally-firmware/{i}" for i in IMAGES} <= members
        assert "tally-firmware/FIRMWARE_VERSION" in members
        assert "tally-firmware/flasher/esp32s3/espota.py" in members
        assert t.extractfile("tally-firmware/tally-firmware.bin").read() == b"\xe9tally-firmware.bin"
    with tarfile.open(out / f"tally-service-{VER}.tar.gz") as t:
        assert set(t.getnames()) == {
            "scripts/strih_tally.py", "scripts/strih_tally_decision.py", "scripts/rig_contract.py", "scripts/cambox_tally.py",
            "scripts/tally-set-id-of.py", "systemd/strih-tally.service.in", "systemd/strih-tally-mdns.service",
            "systemd/cambox-tally.service"}
        assert t.extractfile("scripts/strih_tally.py").read() == (REPO / "scripts/strih_tally.py").read_bytes()
    sums = dict(reversed(line.split("  ", 1)) for line in (out / "SHA256SUMS").read_text().splitlines())
    assert set(sums) == names - {"SHA256SUMS"}
    for name, digest in sums.items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest


def test_the_packed_services_report_the_number_of_the_release(tmp_path):
    """tally#21: the owner reads the version on pages, so the running service says it, not a hash."""
    assert _run(_fw(tmp_path), tmp_path / "out").returncode == 0
    with tarfile.open(tmp_path / "out" / f"tally-service-{VER}.tar.gz") as t:
        t.extractall(tmp_path / "svc", filter="data")
        assert {t.getmember(f"scripts/{n}.py").mode for n in ("strih_tally", "rig_contract")} == {0o644}
    for module, call in (("cambox_tally", "version()"), ("strih_tally", "_version()")):
        code = f"import sys; sys.path.insert(0, {str(tmp_path / 'svc/scripts')!r}); import {module}; print({module}.{call})"
        r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, cwd=tmp_path)
        assert r.stdout.strip() == VER[1:], (module, r.stdout, r.stderr)


def test_packing_twice_gives_the_same_bytes(tmp_path):
    fw = _fw(tmp_path)
    assert _run(fw, tmp_path / "a").returncode == 0
    assert _run(fw, tmp_path / "b").returncode == 0
    assert (tmp_path / "a/SHA256SUMS").read_text() == (tmp_path / "b/SHA256SUMS").read_text()


def test_an_incomplete_firmware_dir_is_refused(tmp_path):
    for missing in IMAGES + ("FIRMWARE_VERSION", "flasher/esp32s3/espota.py"):
        fw = _fw(tmp_path / missing.replace("/", "_"))
        (fw / missing).unlink()
        r = _run(fw, tmp_path / "out")
        assert r.returncode != 0 and missing in r.stderr, (missing, r.stderr)


def test_a_firmware_dir_of_another_firmware_version_is_refused(tmp_path):
    fw = _fw(tmp_path)
    (fw / "FIRMWARE_VERSION").write_text("999\n")
    r = _run(fw, tmp_path / "out")
    assert r.returncode != 0 and "FIRMWARE_VERSION differs" in r.stderr

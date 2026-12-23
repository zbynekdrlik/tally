"""tally#15 (cam2, 23.12.2026): a blank ESP32-S3 does not read its USB serial. Its tty's buffer fills, the
write gives EAGAIN, and cambox-tally took that as an unplugged light: it reopened the port every time before
the 8 s of silence that start the recovery flash, so the new light was never flashed."""
import importlib.util
import os
import pty
import subprocess
import sys
import time
import tty
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "cambox_tally.py"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cambox_tally_c3_2 import _fw  # noqa: E402
from test_cambox_tally_update_1578 import _gray_relay  # noqa: E402

spec = importlib.util.spec_from_file_location("cambox_tally_blank", SCRIPT)
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)


def _fill(slave):
    """Write to the tty until it takes no more, as a light that never reads leaves it. The kernel moves the
    bytes on in the background, which frees room again: full = not one byte taken for 0.3 s."""
    tty.setraw(slave)
    os.set_blocking(slave, False)
    full_since = None
    while full_since is None or time.monotonic() - full_since < 0.3:
        try:
            os.write(slave, b"x")
            full_since = None
        except BlockingIOError:
            full_since = full_since or time.monotonic()
            time.sleep(0.01)


def _run_until(tmp_path, relay, dev, fw, done, seconds):
    drv = tmp_path / "drv.py"
    drv.write_text(
        "import sys, importlib.util\n"
        "spec = importlib.util.spec_from_file_location('ct', %r)\nct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\nct.VERSION_WAIT_S = 1.5\nct.VERSION_ASK_EVERY_S = 0.3\n"
        "ct.POST_FLASH_QUIET_S = 0.2\nct.light_chip = lambda dev, sysfs='/sys': 'esp32s3'\n"
        "sys.argv = ['ct', '--api-port', '0', '--machine-file', '', '--name', 'cam6-usb', '--host', '127.0.0.1',"
        " '--port', '%d', '--device', %r, '--id', '6', '--firmware-dir', %r]\nct.main()\n"
        % (str(SCRIPT), relay.getsockname()[1], dev, str(fw)))
    log = tmp_path / "service.log"
    with open(log, "w") as f:
        p = subprocess.Popen([sys.executable, str(drv)], stdout=f, stderr=subprocess.STDOUT)
    try:
        end = time.time() + seconds
        while time.time() < end and not done(log.read_text()):
            time.sleep(0.05)
    finally:
        p.kill()
        p.wait()
    return log.read_text()


def test_a_blank_light_that_never_reads_gets_its_recovery_flash(tmp_path):
    relay = _gray_relay()
    fw, log = _fw(tmp_path, "Chip is ESP32-S3 (QFN56) (revision v0.2)")
    master, slave = pty.openpty()
    _fill(slave)
    try:
        out = _run_until(tmp_path, relay, os.ttyname(slave), fw,
                         lambda _: log.exists() and "write_flash" in log.read_text(), 10)
    finally:
        os.close(master)
        os.close(slave)
        relay.close()
    assert log.exists(), out
    assert "write_flash 0x0 %s" % (fw / "tally-firmware-esp32s3.bin") in log.read_text(), out
    before = out.split("FLASH ", 1)[0]
    assert " lost: " not in before, out                       # not taken for an unplugged light
    assert before.count("does not read") == 1, out            # said once, not once per pass


def test_a_light_that_answered_and_then_stops_reading_is_reopened(tmp_path):
    """It ran our firmware: the port is opened again (which often wakes it) and its silence counted anew."""
    relay = _gray_relay()
    fw, log = _fw(tmp_path, "")
    (fw / "FIRMWARE_VERSION").write_text("18\n")
    master, slave = pty.openpty()
    _fill(slave)
    # after _fill: its setraw flushes the input, so an answer written before it was sometimes gone (CI, 23.12.2026)
    os.write(master, b"VERSION 18 wifi=set id=6 src=usb ota=set board=esp32s3 letter=E\n")
    try:
        out = _run_until(tmp_path, relay, os.ttyname(slave), fw, lambda out: " lost: " in out, 10)
    finally:
        os.close(master)
        os.close(slave)
        relay.close()
    assert "<- light VERSION 18" in out and " lost: " in out, out
    assert not log.exists(), out


def _spy(monkeypatch, queued):
    calls = []
    monkeypatch.setattr(ct, "unsent", lambda fd: queued)
    monkeypatch.setattr(ct.termios, "tcflush", lambda fd, q: calls.append(("flush", fd, q)))
    monkeypatch.setattr(ct.os, "close", lambda fd: calls.append(("close", fd)))
    return calls


def test_the_unsent_bytes_are_thrown_away_before_the_port_is_closed(monkeypatch):
    """Else the close waits up to 30 s for a light that will not read them."""
    calls = _spy(monkeypatch, 4096)
    ct.close_serial(7)
    assert calls == [("flush", 7, ct.termios.TCOFLUSH), ("close", 7)]


def test_a_light_that_took_everything_is_closed_without_a_flush(monkeypatch):
    calls = _spy(monkeypatch, 0)
    ct.close_serial(7)
    assert calls == [("close", 7)]


def test_an_unplugged_light_still_closes(monkeypatch):
    calls = _spy(monkeypatch, 5)

    def gone(fd, q):
        raise ct.termios.error(5, "Input/output error")
    monkeypatch.setattr(ct.termios, "tcflush", gone)
    ct.close_serial(7)
    assert calls == [("close", 7)]


def test_the_wait_for_the_last_line_has_an_end(monkeypatch):
    """tcdrain would wait forever for a light that does not read, and the service with it."""
    monkeypatch.setattr(ct, "unsent", lambda fd: 9)
    t = time.monotonic()
    ct.drain_serial(7, 0.2)
    assert 0.2 <= time.monotonic() - t < 2
    assert "tcdrain(" not in SCRIPT.read_text()


def test_unsent_of_a_closed_tty_is_nothing():
    master, slave = pty.openpty()
    assert ct.unsent(slave) == 0
    os.close(master)
    os.close(slave)
    assert ct.unsent(slave) == 0


def test_a_silent_light_is_flashed_on_air_a_working_one_waits():
    """Owner 23.12.2026: a blank light shows nothing, so its flash does not wait for the camera to leave program."""
    k = ct.Keeper(2, 18, {}, images={"esp32s3"})
    k.reset(0.0, "esp32s3")
    assert k.flash_blocked("d", 9.0) is not None              # no word from the relay yet
    k.on_relay("TALLY-PVW 5")
    k.on_relay("TALLY-PGM 2")
    k.lines(0.0)
    assert k.flash_reason(9.0, "d").startswith("recovery")
    assert k.flash_blocked("d", 9.0) is None
    k.on_version(ct.parse_version("VERSION 17 wifi=set id=2 src=usb ota=set board=esp32s3 letter=G"))
    assert k.flash_reason(9.0, "d") == "update v17 -> v18"
    assert "on air" in k.flash_blocked("d", 9.0)
    k.flash_done("d", False, 10.0)                            # a failed flash still holds for an hour
    k.on_relay("TALLY-PGM 2")
    assert "failed" in k.flash_blocked("d", 20.0)

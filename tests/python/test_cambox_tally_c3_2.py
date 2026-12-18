"""tally#2 (PP, 16.-18.12.2026): cambox-tally drives and updates the ESP32-C3 ring light. It sits on
Espressif's USB like the S3 (303a:1001), so a silent one is asked by esptool which chip it is; esptool
leaves a C3 in its download mode after hard_reset, so it is started with watchdog_reset; after a flash
the light boots without a line and the relay is rejoined (cam2 + cam5, 17.12.2026: an S3 written to
while it booted stayed deaf on USB)."""
import importlib.util
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "cambox_tally.py"
spec = importlib.util.spec_from_file_location("cambox_tally_c3", SCRIPT)
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cambox_tally_two_boards_1587 import _fake_acm, _globs  # noqa: E402
from test_cambox_tally_update_1578 import _gray_relay  # noqa: E402


def _fw(tmp_path, chip_line):
    """An artifact with all three boards; the S3 esptool logs its argv and, asked chip_id, prints chip_line."""
    fw = tmp_path / "fw"
    (fw / "flasher" / "esp32s3").mkdir(parents=True)
    (fw / "FIRMWARE_VERSION").write_text("14\n")
    for f in ("tally-firmware.bin", "tally-firmware-esp32s3.bin", "tally-firmware-esp32c3.bin"):
        (fw / f).write_bytes(b"\xe9" + f.encode())
    (fw / "flasher" / "esptool.py").write_text("")
    log = tmp_path / "esptool.log"
    (fw / "flasher" / "esp32s3" / "esptool.py").write_text(
        "import sys\nopen(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[-1] == 'chip_id':\n    print('esptool.py v4.14.0')\n    print(%r)\n" % (str(log), chip_line))
    return fw, log


def test_the_c3_has_its_usb_image_written_by_the_s3_esptool(tmp_path):
    fw, _ = _fw(tmp_path, "")
    assert ct.board_image(str(fw), "esp32c3") == str(fw / "tally-firmware-esp32c3.bin")
    (fw / "flasher" / "esp32s3" / "esptool.py").unlink()
    assert ct.board_image(str(fw), "esp32c3") is None


def test_a_c3_is_started_with_its_watchdog_reset_the_others_with_hard_reset():
    c3 = ct.flash_cmd("/fw", "/fw/tally-firmware-esp32c3.bin", "/dev/ttyACM0", "esp32c3")[1:]
    assert c3 == ["/fw/flasher/esp32s3/esptool.py", "--chip", "esp32c3", "--port", "/dev/ttyACM0", "--baud",
                  "230400", "--before", "default_reset", "--after", "watchdog_reset", "write_flash", "0x0",
                  "/fw/tally-firmware-esp32c3.bin"]
    for board in ("esp8266", "esp32s3"):
        cmd = ct.flash_cmd("/fw", "/fw/x.bin", "/dev/ttyACM0", board)
        assert cmd[cmd.index("--after") + 1] == "hard_reset"


def test_detect_board_reads_the_chip_esptool_names(tmp_path):
    for line, want in (("Chip is ESP32-C3 (QFN32) (revision v0.4)", "esp32c3"),
                       ("Detecting chip type... ESP32-S3", "esp32s3"),
                       ("Chip is ESP32-C6 (revision v0.0)", None),
                       ("A fatal error occurred: Failed to connect to Espressif device", None)):
        fw, log = _fw(tmp_path / want.__repr__() / line[:6].replace(" ", "_"), line)
        assert ct.detect_board(str(fw), "/dev/ttyACM9") == want, line
        assert log.read_text() == "--chip auto --port /dev/ttyACM9 --before default_reset --after no_reset chip_id\n"


def test_detect_board_without_the_esptool_says_nothing(tmp_path):
    assert ct.detect_board(str(tmp_path), "/dev/ttyACM0") is None


def test_a_serial_by_id_link_is_read_as_its_tty(tmp_path):
    """--device /dev/serial/by-id/...: the USB id is the link target's (cam5, 17.12.2026, two lights on a hub
    were reported as esp8266)."""
    _fake_acm(tmp_path, "ttyACM0", "303a")
    byid = tmp_path / "dev" / "serial" / "by-id"
    byid.mkdir(parents=True)
    (byid / "usb-Espressif_D4").symlink_to("../../ttyACM0")
    assert ct.light_chip(str(byid / "usb-Espressif_D4"), str(tmp_path / "sys")) == "esp32s3"
    assert ct.find_light(_globs(tmp_path), str(tmp_path / "sys")) == str(tmp_path / "dev" / "ttyACM0")


def test_a_silent_c3_is_asked_its_chip_flashed_with_its_image_then_left_quiet(tmp_path):
    """The real run loop on a pty: the light never answers, the relay says gray. esptool names an
    ESP32-C3: the C3 image is written and the light started with watchdog_reset; after the flash the
    relay is joined again and the light gets no line for POST_FLASH_QUIET_S."""
    relay = _gray_relay()
    fw, log = _fw(tmp_path, "Chip is ESP32-C3 (QFN32) (revision v0.4)")
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    drv = tmp_path / "drv.py"
    drv.write_text(
        "import sys, importlib.util\n"
        "spec = importlib.util.spec_from_file_location('ct', %r)\nct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\nct.VERSION_WAIT_S = 1.0\nct.VERSION_ASK_EVERY_S = 0.3\n"
        "ct.POST_FLASH_QUIET_S = 1.5\nct.FLASH_FAIL_HOLD_S = 3600\n"
        "ct.light_chip = lambda dev, sysfs='/sys': 'esp32s3'\n"
        "sys.argv = ['ct', '--api-port', '0', '--machine-file', '', '--name', 'cam6-usb', '--host', '127.0.0.1',"
        " '--port', '%d', '--device', %r, '--id', '6', '--firmware-dir', %r]\nct.main()\n"
        % (str(SCRIPT), relay.getsockname()[1], dev, str(fw)))
    p = subprocess.Popen([sys.executable, str(drv)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    got, flashed_at, after = b"", None, []
    try:
        end = time.time() + 15
        while time.time() < end:
            if flashed_at is None and log.exists() and "write_flash" in log.read_text():
                flashed_at = time.time()
            r, _, _ = select.select([master], [], [], 0.05)
            if r:
                data = os.read(master, 4096)
                got += data
                if flashed_at is not None:
                    after.append((time.time() - flashed_at, data))
            if flashed_at is not None and time.time() - flashed_at > 3.5:
                break
    finally:
        p.kill()
        out = p.communicate()[0]
        os.close(master)
        os.close(slave)
        relay.close()
    assert log.read_text().splitlines() == [
        "--chip auto --port %s --before default_reset --after no_reset chip_id" % dev,
        "--chip esp32c3 --port %s --baud 230400 --before default_reset --after watchdog_reset write_flash 0x0 %s"
        % (dev, fw / "tally-firmware-esp32c3.bin")], out
    assert "esptool says esp32c3" in out and "the esp32c3 image" in out
    assert after, out                                   # the light is driven again afterwards
    assert min(t for t, _ in after) >= 1.3, after      # nothing while it boots
    assert out.count("joined as cam6-usb") >= 2, out    # the relay rejoined: the state of now

"""issue 1587 (owner 10.12.2026): cambox-tally drives and updates BOTH tally boards: the old ESP8266
behind a CH340 (USB id 1a86, /dev/ttyUSB*) and the new ESP32-S3 8x8 matrix on its native USB
(Espressif 303a, /dev/ttyACM*). The light's VERSION board picks the image; a silent light is taken by
its USB id."""
import importlib.util
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "cambox_tally.py"
spec = importlib.util.spec_from_file_location("cambox_tally", SCRIPT)
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_cambox_tally_1578 import _fake_tty  # noqa: E402  (a CH340: port node under the interface)
from test_cambox_tally_update_1578 import _gray_relay  # noqa: E402

V4_S3 = "VERSION 4 wifi=set id=6 src=nvs ota=set board=esp32s3"


def _fake_acm(tmp_path, name, vendor):
    """A CDC-ACM tty (the ESP32-S3's native USB): its device link is the USB interface itself."""
    iface = tmp_path / "sys" / "devices" / "usb2" / "2-3" / "2-3:1.0"
    iface.mkdir(parents=True)
    (tmp_path / "sys" / "devices" / "usb2" / "2-3" / "idVendor").write_text(vendor + "\n")
    tty = tmp_path / "sys" / "class" / "tty" / name
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(iface)
    (tmp_path / "dev").mkdir(exist_ok=True)
    (tmp_path / "dev" / name).write_text("")


def _globs(tmp_path):
    return [str(tmp_path / "dev" / "ttyUSB*"), str(tmp_path / "dev" / "ttyACM*")]


# ---- finding the light ----------------------------------------------------------------------------


def test_the_s3_light_is_found_on_its_native_usb(tmp_path):
    _fake_acm(tmp_path, "ttyACM0", "303a")
    sysfs = str(tmp_path / "sys")
    assert ct.find_light(_globs(tmp_path), sysfs=sysfs) == str(tmp_path / "dev" / "ttyACM0")
    assert ct.light_chip(str(tmp_path / "dev" / "ttyACM0"), sysfs=sysfs) == "esp32s3"


def test_the_old_light_is_still_found_behind_its_ch340(tmp_path):
    _fake_tty(tmp_path, "ttyUSB0", "1a86")
    sysfs = str(tmp_path / "sys")
    assert ct.find_light(_globs(tmp_path), sysfs=sysfs) == str(tmp_path / "dev" / "ttyUSB0")
    assert ct.light_chip(str(tmp_path / "dev" / "ttyUSB0"), sysfs=sysfs) == "esp8266"


def test_another_serial_device_is_never_taken_for_a_light(tmp_path):
    _fake_tty(tmp_path, "ttyUSB0", "0403")   # an FTDI adapter
    _fake_acm(tmp_path, "ttyACM0", "2341")   # an Arduino
    sysfs = str(tmp_path / "sys")
    assert ct.find_light(_globs(tmp_path), sysfs=sysfs) is None
    assert ct.light_chip(str(tmp_path / "dev" / "ttyUSB0"), sysfs=sysfs) is None
    assert ct.light_chip(str(tmp_path / "dev" / "ttyXYZ"), sysfs=sysfs) is None  # no sysfs at all


def test_an_ftdi_on_ttyusb_does_not_hide_an_s3_on_ttyacm(tmp_path):
    _fake_tty(tmp_path, "ttyUSB0", "0403")
    _fake_acm(tmp_path, "ttyACM0", "303a")
    assert ct.find_light(_globs(tmp_path), sysfs=str(tmp_path / "sys")) == str(tmp_path / "dev" / "ttyACM0")


def test_the_service_looks_on_ttyusb_and_ttyacm_by_default():
    assert ct.DEFAULT_GLOBS == ("/dev/ttyUSB*", "/dev/ttyACM*")
    assert ct.LIGHT_USB_CHIPS == {"1a86": "esp8266", "303a": "esp32s3"}
    src = SCRIPT.read_text()
    assert "find_light(args.glob or DEFAULT_GLOBS)" in src and 'action="append"' in src


# ---- VERSION and the board ------------------------------------------------------------------------


def test_a_v4_version_names_the_board_and_the_s3_id_sources():
    # v5 (issue 1587): + letter, None before v5; v11 (issue 1595): + wififp, None before v11
    assert ct.parse_version(V4_S3) == {"fw": 4, "wifi": "set", "id": 6, "src": "nvs", "ota": "set",
                                       "board": "esp32s3", "letter": None, "wififp": None}
    assert ct.parse_version("VERSION 4 wifi=none id=0 src=none ota=none board=esp32s3")["src"] == "none"
    assert ct.parse_version("VERSION 4 wifi=set id=3 src=usb ota=set board=esp8266")["board"] == "esp8266"


def test_an_unknown_field_never_makes_a_light_look_silent():
    """A later firmware adding a field must not be read as 'no answer' (that means a recovery flash)."""
    info = ct.parse_version("VERSION 5 wifi=set id=2 src=usb ota=set board=esp32s3 heap=12345 x=")
    assert info is not None and info["fw"] == 5 and info["board"] == "esp32s3"
    assert ct.parse_version("VERSION 4 wifi=set id=6 board=ESP32-S3")["board"] == "esp8266"  # junk: the default
    for bad in ("VERSION 4 id=6", "VERSION 4 wifi=maybe id=6", "VERSION 4 wifi=set id=x6", "VERSION 4 wifi=set id=٣"):
        assert ct.parse_version(bad) is None, bad


def test_the_board_is_the_lights_word_else_its_usb_vendors():
    k = ct.Keeper(6, 4, {})
    k.reset(0.0, "esp32s3")
    assert k.board() == "esp32s3"                 # silent: by its USB id
    k.on_version(ct.parse_version("VERSION 3 wifi=set id=6 src=usb ota=set"))
    assert k.board() == "esp8266"                 # a v3 light is an ESP8266, whatever the USB says
    k.reset(1.0)
    assert k.board() == "esp32s3"                 # a reopen without a chip keeps the USB one
    k.on_version(ct.parse_version(V4_S3))
    assert k.board() == "esp32s3"


def test_an_older_s3_is_updated_when_gray_with_its_own_image():
    k = ct.Keeper(6, 5, {}, images={"esp8266", "esp32s3"})
    k.reset(0.0, "esp32s3")
    k.on_version(ct.parse_version(V4_S3))
    assert k.flash_reason(1.0, "d") == "update v4 -> v5"
    k.on_relay("TALLY-PVW 6")
    k.on_relay("TALLY-PGM 1")
    assert "on air" in k.flash_blocked("d", 1.0)
    k.on_relay("TALLY-PVW 2")
    assert k.flash_blocked("d", 1.0) is None


def test_a_board_without_an_image_is_left_alone():
    k = ct.Keeper(6, 5, {}, images={"esp8266"})
    k.reset(0.0, "esp32s3")
    k.on_relay("TALLY-PVW 0")
    k.on_relay("TALLY-PGM 0")
    k.on_version(ct.parse_version(V4_S3))
    assert "no esp32s3 image" in k.flash_blocked("d", 1.0)
    k2 = ct.Keeper(6, 5, {}, images={"esp8266", "esp32s3"})
    k2.reset(0.0, "esp32s3")
    k2.on_version(ct.parse_version("VERSION 4 wifi=set id=6 src=nvs ota=set board=esp32c3"))
    assert "no esp32c3 image" in k2.flash_blocked("d", 1.0)


def test_an_s3_light_still_gets_the_id_wifi_and_ota_lines():
    k = ct.Keeper(6, 4, {"SSID": "venue", "PASSWORD": "pw", "OTA": "ota-pw"})
    k.reset(0.0, "esp32s3")
    k.on_version(ct.parse_version("VERSION 4 wifi=none id=0 src=none ota=none board=esp32s3"))
    assert k.lines(1.0) == [b"SET-WIFI venue\tpw\n", b"SET-OTA ota-pw\n"]
    k.on_version(ct.parse_version("VERSION 4 wifi=set id=0 src=none ota=set board=esp32s3"))
    assert k.lines(2.0) == [b"SET-ID 6\n"]


# ---- the image and the flash ----------------------------------------------------------------------


def _fw(tmp_path, s3_esptool=True):
    fw = tmp_path / "fw"
    (fw / "flasher" / "esp32s3").mkdir(parents=True)
    (fw / "FIRMWARE_VERSION").write_text("5\n")
    (fw / "tally-firmware.bin").write_bytes(b"\xe9old")
    (fw / "tally-firmware-esp32s3.bin").write_bytes(b"\xe9merged")
    (fw / "tally-firmware-esp32s3-ota.bin").write_bytes(b"\xe9app")
    (fw / "flasher" / "esptool.py").write_text("")
    if s3_esptool:
        (fw / "flasher" / "esp32s3" / "esptool.py").write_text("")
    return fw


def test_each_board_has_its_usb_image(tmp_path):
    fw = _fw(tmp_path)
    assert ct.board_image(str(fw), "esp8266") == str(fw / "tally-firmware.bin")
    assert ct.board_image(str(fw), "esp32s3") == str(fw / "tally-firmware-esp32s3.bin")  # the merged one
    assert ct.board_image(str(fw), "esp32c3") is None
    (fw / "flasher" / "esp32s3" / "esptool.py").unlink()
    assert ct.board_image(str(fw), "esp32s3") is None        # no esptool that knows the chip
    (fw / "tally-firmware.bin").write_bytes(b"")
    assert ct.board_image(str(fw), "esp8266") is None


def test_the_flash_command_per_chip():
    assert ct.flash_cmd("/fw", "/fw/tally-firmware.bin", "/dev/ttyUSB0")[1:] == [
        "/fw/flasher/esptool.py", "--chip", "esp8266", "--port", "/dev/ttyUSB0", "--baud", "230400",
        "--before", "default_reset", "--after", "hard_reset", "write_flash", "0x0", "/fw/tally-firmware.bin"]
    assert ct.flash_cmd("/fw", "/fw/tally-firmware-esp32s3.bin", "/dev/ttyACM0", "esp32s3")[1:] == [
        "/fw/flasher/esp32s3/esptool.py", "--chip", "esp32s3", "--port", "/dev/ttyACM0", "--baud", "230400",
        "--before", "default_reset", "--after", "hard_reset", "write_flash", "0x0", "/fw/tally-firmware-esp32s3.bin"]


def test_a_flash_without_an_image_fails_instead_of_crashing():
    ok, detail = ct.flash("/fw", None, "/dev/ttyACM0", "esp32s3")
    assert not ok and "no esp32s3 image" in detail


def test_a_silent_s3_on_its_native_usb_gets_the_merged_image_end_to_end(tmp_path):
    """The real run loop: a pty stands in for the S3's ttyACM (the driver makes its USB id say esp32s3),
    the light never answers, the relay says gray: one UPDATING line, then the S3 esptool with
    --chip esp32s3 and the merged image; the esp8266 esptool is never run."""
    relay = _gray_relay()
    fw = _fw(tmp_path)
    log8, log32 = tmp_path / "flash8266", tmp_path / "flash32"
    (fw / "flasher" / "esptool.py").write_text("open(%r, 'a').write('ran')\n" % str(log8))
    (fw / "flasher" / "esp32s3" / "esptool.py").write_text(
        "import sys\nopen(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n" % str(log32))
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    drv = tmp_path / "drv.py"
    drv.write_text(
        "import sys\nimport importlib.util\n"
        "spec = importlib.util.spec_from_file_location('ct', %r)\nct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\nct.VERSION_WAIT_S = 1.0\nct.VERSION_ASK_EVERY_S = 0.3\n"
        "ct.light_chip = lambda dev, sysfs='/sys': 'esp32s3'\n"
        "sys.argv = ['ct', '--name', 'cam6-usb', '--host', '127.0.0.1', '--port', '%d', '--device', %r,"
        " '--id', '6', '--firmware-dir', %r]\nct.main()\n"
        % (str(SCRIPT), relay.getsockname()[1], dev, str(fw)))
    p = subprocess.Popen([sys.executable, str(drv)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    got = b""
    try:
        end = time.time() + 12
        while time.time() < end and not (log32.exists() and got.count(b"VERSION?") >= 4):
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                got += os.read(master, 4096)
    finally:
        p.kill()
        out = p.communicate()[0]
        os.close(master)
        os.close(slave)
        relay.close()
    assert log32.read_text().splitlines() == [
        "--chip esp32s3 --port %s --baud 230400 --before default_reset --after hard_reset write_flash 0x0 %s"
        % (dev, fw / "tally-firmware-esp32s3.bin")], out
    assert not log8.exists(), out
    assert b"UPDATING\n" in got
    assert "USB says esp32s3" in out and "the esp32s3 image" in out


def test_the_cambox_deploy_installs_the_s3_images_and_flasher(tmp_path):
    """The live program embeds tally_fw_install by `declare -f`: it must carry the image list too."""
    from test_cambox_tally_deploy_1578 import SECRETS, _cli
    r, _box = _cli(tmp_path, "--apply", "--box", "cam3", "--ip", "192.0.2.5", secrets=SECRETS)
    tally = tmp_path / "root/usr/local/lib/camera-box/tally"
    for f in ("tally-firmware.bin", "tally-firmware-esp32s3.bin", "tally-firmware-esp32s3-ota.bin",
              "flasher/esp32s3/esptool.py", "flasher/esp32s3/espota.py"):
        assert (tally / f).is_file(), (f, r.stdout + r.stderr)
    assert "missing or empty" not in r.stderr and "ESP32-S3" not in r.stderr

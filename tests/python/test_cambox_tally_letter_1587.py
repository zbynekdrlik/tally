"""Issue 1587 (owner 11.12.2026): a light's letter survives its cambox updating it over USB.

The ESP32-S3 is flashed with the merged image (bootloader + partitions + app), which clears its NVS:
the WiFi, the OTA password and the id come back from the cambox at once, the letter did not -- the
owner names a light by its letter ("A"), so a cambox update lost the name. cambox-tally now keeps the
letter the light reported before the flash and sends SET-LETTER once the updated light reports none."""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "cambox_tally.py"
spec = importlib.util.spec_from_file_location("cambox_tally", SCRIPT)
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)

CONF = {"SSID": "venue", "PASSWORD": "pw", "OTA": "ota-pw"}


def test_version_reports_the_letter_or_none():
    assert ct.parse_version("VERSION 8 wifi=set id=2 src=usb ota=set board=esp32s3 letter=A")["letter"] == "A"
    assert ct.parse_version("VERSION 8 wifi=set id=2 src=usb ota=set board=esp32s3 letter=-")["letter"] is None
    assert ct.parse_version("VERSION 4 wifi=set id=6 src=nvs ota=set board=esp32s3")["letter"] is None
    assert ct.parse_version("VERSION 8 wifi=set id=2 src=usb ota=set board=esp32s3 letter=a")["letter"] is None


def _gray(k):
    k.on_relay("TALLY-PVW 1")
    k.on_relay("TALLY-PGM 3")


def test_an_update_puts_the_letter_back():
    k = ct.Keeper(2, 9, CONF, images={"esp8266", "esp32s3"})
    k.reset(0.0, "esp32s3")
    _gray(k)
    k.on_version(ct.parse_version("VERSION 7 wifi=set id=2 src=usb ota=set board=esp32s3 letter=A"))
    assert k.flash_reason(1.0, "d") == "update v7 -> v9" and k.flash_blocked("d", 1.0) is None
    k.flash_done("d", True, 2.0)
    # the updated light: merged image, NVS empty
    k.on_version(ct.parse_version("VERSION 9 wifi=none id=0 src=none ota=none board=esp32s3 letter=-"))
    assert k.lines(3.0) == [b"SET-WIFI venue\tpw\n", b"SET-OTA ota-pw\n"]
    k.on_version(ct.parse_version("VERSION 9 wifi=set id=0 src=none ota=set board=esp32s3 letter=-"))
    assert k.lines(4.0) == [b"SET-LETTER A\n"]
    k.on_version(ct.parse_version("VERSION 9 wifi=set id=0 src=none ota=set board=esp32s3 letter=A"))
    assert k.lines(5.0) == [b"SET-ID 2\n"]
    assert b"SET-LETTER" not in b"".join(k.lines(20.0))   # once, never again


def test_a_failed_flash_or_a_light_without_a_letter_gets_no_letter():
    k = ct.Keeper(2, 9, CONF, images={"esp8266", "esp32s3"})
    k.reset(0.0, "esp32s3")
    _gray(k)
    k.on_version(ct.parse_version("VERSION 7 wifi=set id=2 src=usb ota=set board=esp32s3 letter=A"))
    k.flash_done("d", False, 2.0)
    k.on_version(ct.parse_version("VERSION 7 wifi=set id=2 src=usb ota=set board=esp32s3 letter=-"))
    assert b"SET-LETTER" not in b"".join(k.lines(3.0))
    k2 = ct.Keeper(2, 9, CONF, images={"esp8266", "esp32s3"})
    k2.reset(0.0, "esp32s3")
    _gray(k2)
    k2.on_version(ct.parse_version("VERSION 7 wifi=set id=2 src=usb ota=set board=esp32s3 letter=-"))
    k2.flash_done("d", True, 2.0)
    k2.on_version(ct.parse_version("VERSION 9 wifi=set id=0 src=none ota=set board=esp32s3 letter=-"))
    assert b"SET-LETTER" not in b"".join(k2.lines(3.0))


def test_a_light_that_already_has_a_letter_keeps_its_own():
    k = ct.Keeper(2, 9, CONF, images={"esp8266", "esp32s3"})
    k.reset(0.0, "esp32s3")
    _gray(k)
    k.on_version(ct.parse_version("VERSION 7 wifi=set id=2 src=usb ota=set board=esp32s3 letter=A"))
    k.flash_done("d", True, 2.0)
    # a different light on the same port after the flash (unplugged, another one plugged in)
    k.on_version(ct.parse_version("VERSION 9 wifi=set id=0 src=none ota=set board=esp32s3 letter=C"))
    assert b"SET-LETTER" not in b"".join(k.lines(3.0))

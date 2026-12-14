"""issue 1578 (owner 8.12.2026): a tally light on its cambox's USB is driven over USB by cambox-tally,
WiFi is the fallback. These test the service's pure pieces: which relay texts reach the light and
the WebSocket framing it speaks with the strih-tally relay.
"""
import importlib.util
import struct
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "cambox_tally.py"
spec = importlib.util.spec_from_file_location("cambox_tally", SCRIPT)
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)


def test_tally_frames_become_one_line_each():
    assert ct.light_line("TALLY-PGM 3") == b"TALLY-PGM 3\n"
    assert ct.light_line(" TALLY-PVW 0 ") == b"TALLY-PVW 0\n"
    assert ct.light_line("TALLY-TRS") == b"TALLY-TRS\n"
    assert ct.light_line("SET-LUMINANCE 120") == b"SET-LUMINANCE 120\n"


def test_join_junk_and_injected_lines_never_reach_the_light():
    for text in ("JOIN ESP-61BC67-1", "", "hello", "TALLY-PGM 1\nTALLY-PGM 2", "TALLY-PGM 1\rTALLY-PGM 2",
                 "TALLY-PGM2 7", "TALLY-PGM " + "9" * 80):
        assert ct.light_line(text) is None, text


def test_client_frame_is_masked_and_round_trips():
    frame = ct.ws_frame("JOIN cam3-usb")
    assert frame[0] == 0x81 and frame[1] & 0x80
    n = frame[1] & 0x7F
    mask, payload = frame[2:6], frame[6:6 + n]
    assert bytes(b ^ mask[i % 4] for i, b in enumerate(payload)) == b"JOIN cam3-usb"


def test_server_frames_parse_incrementally():
    one = bytes([0x81, 11]) + b"TALLY-PGM 3"
    two = bytes([0x81, 11]) + b"TALLY-PVW 4"
    buf = one + two[:5]
    op, payload, rest = ct.ws_parse(buf)
    assert (op, payload) == (1, b"TALLY-PGM 3")
    assert ct.ws_parse(rest) is None  # the second frame is not complete yet
    op, payload, rest = ct.ws_parse(rest + two[5:])
    assert (op, payload, rest) == (1, b"TALLY-PVW 4", b"")


def test_a_16_bit_length_frame_parses():
    text = b"x" * 300
    op, payload, rest = ct.ws_parse(bytes([0x81, 126]) + struct.pack(">H", 300) + text)
    assert payload == text and rest == b""


def test_an_oversized_frame_is_refused_not_buffered_forever():
    with pytest.raises(ValueError):
        ct.ws_parse(bytes([0x81, 126]) + struct.pack(">H", ct.FRAME_MAX + 1))
    with pytest.raises(ValueError):
        ct.ws_parse(bytes([0x81, 127]) + b"\0" * 8)


# --- the unit (its installer, scripts/lib/cambox-tally.sh, stays in camera-box: camera-box#1599) ------
REPO = SCRIPT.parent.parent
UNIT = REPO / "systemd" / "cambox-tally.service"


def test_unit_runs_the_installed_copy_off_the_capture_core():
    unit = UNIT.read_text()
    assert "ExecStart=/usr/bin/python3 /usr/local/sbin/cambox-tally --name %l-usb" in unit
    affinity = [l for l in unit.splitlines() if l.startswith("CPUAffinity=")]
    assert affinity == ["CPUAffinity=0 1 2"]  # never core 3, camera-box's isolated capture core
    assert "SupplementaryGroups=dialout" in unit and "Restart=always" in unit


def _fake_tty(tmp_path, name, vendor):
    """sysfs as the kernel lays out a USB serial port: the tty's device link points at the port node
    under the USB interface, and idVendor sits on the USB device two levels up (dev1 8.12.2026)."""
    port = tmp_path / "sys" / "devices" / "usb1" / "1-5" / "1-5:1.0" / name
    port.mkdir(parents=True)
    (tmp_path / "sys" / "devices" / "usb1" / "1-5" / "idVendor").write_text(vendor + "\n")
    tty = tmp_path / "sys" / "class" / "tty" / name
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(port)
    (tmp_path / "dev").mkdir(exist_ok=True)
    (tmp_path / "dev" / name).write_text("")


def test_find_light_reads_the_usb_device_vendor_1578(tmp_path):
    _fake_tty(tmp_path, "ttyUSB0", "1a86")
    found = ct.find_light(str(tmp_path / "dev" / "ttyUSB*"), sysfs=str(tmp_path / "sys"))
    assert found == str(tmp_path / "dev" / "ttyUSB0")


def test_find_light_skips_another_usb_serial_1578(tmp_path):
    _fake_tty(tmp_path, "ttyUSB0", "0403")  # an FTDI adapter, not a light
    assert ct.find_light(str(tmp_path / "dev" / "ttyUSB*"), sysfs=str(tmp_path / "sys")) is None

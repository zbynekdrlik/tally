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

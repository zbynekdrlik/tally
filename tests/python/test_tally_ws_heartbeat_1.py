"""tally#1: the light must not cut its own relay connection when the WiFi only stalls for a moment.

22.12.2026, strih-snv: ping to light C took up to 3.7 s. The heartbeat allowed a pong 3 s, twice, and the
light dropped off the relay 11 times in 90 minutes with its WiFi still linked.
"""
import re
from pathlib import Path

SKETCH = Path(__file__).resolve().parents[2] / "tally/esp/WsTally/WsTally.ino"
LONGEST_STALL_MS = 3667


def _code():
    return re.sub(r"//[^\n]*", "", SKETCH.read_text(encoding="utf-8"))


def _heartbeat():
    calls = re.findall(r"webSocket\.enableHeartbeat\((\d+),\s*(\d+),\s*(\d+)\)", _code())
    assert len(calls) == 1
    return tuple(int(n) for n in calls[0])


def _case(name):
    return re.search(r"case WStype_" + name + r":(.*?)break;", _code(), re.S).group(1)


def test_a_stall_twice_the_longest_measured_one_keeps_the_connection():
    _, pong_ms, _ = _heartbeat()
    assert pong_ms >= 2 * LONGEST_STALL_MS


def test_one_late_pong_never_cuts_and_a_dead_relay_is_noticed_within_30_s():
    ping_ms, pong_ms, count = _heartbeat()
    assert count >= 2  # 0 would never disconnect
    assert ping_ms + count * pong_ms <= 30000


def test_the_disconnect_line_says_how_long_the_relay_was_silent():
    line = re.search(r"Disconnected![^;]*;", _case("DISCONNECTED"), re.S).group(0)
    assert "pong_age=" in line and "frame_age=" in line
    assert "last_pong_ms" in line and "last_frame_ms" in line
    assert "last_pong_ms = millis()" in _case("PONG")
    assert "last_frame_ms = millis()" in _case("TEXT")
    connected = _case("CONNECTED")  # the ages count from this connection, not from an older one
    assert "last_pong_ms = " in connected and "last_frame_ms = " in connected

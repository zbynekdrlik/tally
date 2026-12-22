"""tally#1: the light must not cut its own relay connection while the relay is still heard.

22.12.2026, strih-snv: ping to light C took up to 3.7 s. The library's heartbeat allowed a pong 3 s, twice,
and the light dropped off the relay 11 times in 90 minutes with its WiFi still linked. A more patient
heartbeat (8 s) still cut once in four 11 s stalls of the light's packets: the pong was 26 s old, but the
relay's last tally frame only 8.8 s, so the light showed the right colour. Any word from the relay counts.
"""
import asyncio
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

REPO = Path(__file__).resolve().parents[2]
ESP = REPO / "tally/esp/WsTally"
sys.path.insert(0, str(REPO / "scripts"))
import strih_tally  # noqa: E402

DRIVER = r"""
#include <stdio.h>
#include <stdlib.h>
#include "tally_roam.h"
/* <now> <last_pong> <last_frame> -> 1 = the relay is silent, cut */
int main(int argc, char **argv) {
  (void)argc;
  printf("%d\n", tally_relay_silent((uint32_t)strtoul(argv[1], 0, 10), (uint32_t)strtoul(argv[2], 0, 10),
                                    (uint32_t)strtoul(argv[3], 0, 10)));
  return 0;
}
"""


@pytest.fixture(scope="module", params=["gcc", "g++"])
def silent(request, tmp_path_factory):
    assert shutil.which(request.param), f"{request.param} is needed to compile the light's header"
    d = tmp_path_factory.mktemp("hb")
    src = d / ("t.c" if request.param == "gcc" else "t.cpp")
    src.write_text(DRIVER)
    subprocess.run([request.param, "-Wall", "-Werror", "-I", str(ESP), str(src), "-o", str(d / "t")], check=True)
    return lambda *a: subprocess.run([str(d / "t"), *map(str, a)], check=True, capture_output=True,
                                     text=True).stdout.strip() == "1"


def _code():
    return re.sub(r"//[^\n]*", "", (ESP / "WsTally.ino").read_text(encoding="utf-8"))


def _case(name):
    return re.search(r"case WStype_" + name + r":(.*?)break;", _code(), re.S).group(1)


def test_a_relay_heard_by_frames_alone_is_kept(silent):
    assert not silent(126006, 100000, 117164)  # the live cut of 22.12.2026: pong 26 s old, frame 8.8 s


def test_a_relay_heard_by_pongs_alone_is_kept(silent):
    assert not silent(200000, 195000, 100000)


def test_a_silent_relay_is_cut_after_30_s_and_not_before(silent):
    assert not silent(129999, 100000, 100000)
    assert silent(130000, 100000, 100000)


def test_an_event_later_than_the_loops_now_is_not_a_silence(silent):
    assert not silent(100000, 100007, 100007)


def test_the_millis_wrap_is_no_silence(silent):
    assert not silent(5000, 4294967295, 4294967000)
    assert silent(40000, 4294967295, 4294967000)


def test_the_sketch_cuts_only_on_that_rule_and_the_library_never():
    calls = re.findall(r"webSocket\.enableHeartbeat\((\d+),\s*(\d+),\s*(\d+)\)", _code())
    assert len(calls) == 1
    ping_ms, _, count = (int(n) for n in calls[0])
    assert count == 0, "the library must not cut on late pongs"
    assert 0 < ping_ms <= 10000  # at least two pings before the 30 s are over
    assert re.search(r"if \(io_status && tally_relay_silent\(currentMillis, last_pong_ms, last_frame_ms\)\) \{[^}]*"
                     r"webSocket\.disconnect\(\);", _code(), re.S)


def test_the_disconnect_line_says_how_long_the_relay_was_silent():
    line = re.search(r"Disconnected![^;]*;", _case("DISCONNECTED"), re.S).group(0)
    assert "pong_age=" in line and "frame_age=" in line
    assert "last_pong_ms" in line and "last_frame_ms" in line
    assert "last_pong_ms = millis()" in _case("PONG")
    assert "last_frame_ms = millis()" in _case("TEXT")
    connected = _case("CONNECTED")  # the ages count from this connection, not from an older one
    assert "last_pong_ms = " in connected and "last_frame_ms = " in connected


def test_a_failed_connection_try_is_not_logged_as_a_lost_relay():
    """The library fires DISCONNECTED for a failed handshake too; the ages then belong to an older connection."""
    case = _case("DISCONNECTED")
    lost, failed = re.search(r"if \(io_status\) \{(.*?)\} else \{(.*?)\}", case, re.S).groups()
    assert "Disconnected!" in lost and "pong_age=" in lost
    assert "_age=" not in failed and "Disconnected!" not in failed


def test_the_relay_waits_longer_for_a_light_than_the_light_waits_for_it():
    """The relay's own keepalive must not cut a stalled light before the light's 30 s rule applies."""
    silent_ms = int(re.search(r"#define TALLY_RELAY_SILENT_MS (\d+)", (ESP / "tally_roam.h").read_text()).group(1))

    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        srv = await t.start_server("127.0.0.1", 0)
        async with connect(f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}/") as light:
            await light.send("JOIN ESP-D40592-3 id=3 src=nvs fw=18 board=esp32s3 letter=B")
            for _ in range(50):
                if t.joined:
                    break
                await asyncio.sleep(0.02)
            conn, = t.joined
            assert conn.ping_interval  # a light without power must still be noticed
            assert silent_ms / 1000 < conn.ping_timeout <= 60
        await t.close()
    asyncio.run(go())

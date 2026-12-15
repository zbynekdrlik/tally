"""tally#1 + tally#2, firmware v12: the light reports its link (RSSI, the S3's temperature) to strih-tally,
moves to a stronger AP of its WiFi, and the S3 matrix steps its brightness down when hot.

tally/esp/WsTally/tally_roam.h is pure C: compiled here on the host as C and as C++ (the Arduino build
reads it as C++), like tally_matrix.h. The sketch wiring is read as text; the strih side runs for real."""
import asyncio
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

REPO = Path(__file__).resolve().parent.parent.parent
HEADER = REPO / "tally/esp/WsTally/tally_roam.h"
SKETCH = REPO / "tally/esp/WsTally/WsTally.ino"
sys.path.insert(0, str(REPO / "scripts"))
import strih_tally  # noqa: E402
import strih_tally_decision as decision  # noqa: E402

DRIVER = r'''
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include "tally_roam.h"
/* r <cur_rssi> <cur_bssid_last_byte> [<rssi> <bssid_last_byte> <same> ...] -> the pick
   h <cap> <prev_step> <temp> [<temp> ...] -> "<cap> <step>" after each reading in turn ("nan" = NAN) */
int main(int argc, char **argv) {
  if (argv[1][0] == 'h') {
    uint8_t cap = (uint8_t)atoi(argv[2]);
    int step = atoi(argv[3]);
    for (int i = 4; i < argc; i++) {
      float t = argv[i][0] == 'n' ? NAN : (float)atof(argv[i]);
      step = tally_heat_step_next(step, t);
    }
    printf("%d %d\n", (int)tally_heat_cap_at(cap, step), step);
    return 0;
  }
  uint8_t cur[6] = {0xd4, 0x05, 0x92, 0, 0, (uint8_t)atoi(argv[3])};
  int n = (argc - 4) / 3;
  int rssi[16];
  uint8_t bssid[16 * 6];
  uint8_t same[16];
  for (int i = 0; i < n; i++) {
    rssi[i] = atoi(argv[4 + 3 * i]);
    uint8_t b[6] = {0xd4, 0x05, 0x92, 0, 0, (uint8_t)atoi(argv[5 + 3 * i])};
    for (int k = 0; k < 6; k++) bssid[6 * i + k] = b[k];
    same[i] = (uint8_t)atoi(argv[6 + 3 * i]);
  }
  printf("%d\n", tally_roam_pick(atoi(argv[2]), cur, n, rssi, bssid, same));
  return 0;
}
'''


@pytest.fixture(scope="module", params=["cc", "c++"])
def prog(request, tmp_path_factory):
    """The driver built from the header. A missing compiler FAILS (CI's ubuntu runner has both)."""
    compiler = shutil.which(request.param)
    assert compiler, f"{request.param} is required to test tally_roam.h"
    d = tmp_path_factory.mktemp(request.param.replace("+", "p"))
    src = d / ("drv.c" if request.param == "cc" else "drv.cpp")
    src.write_text(DRIVER)
    exe = d / "drv"
    subprocess.run([compiler, "-Wall", "-Werror", "-I", str(HEADER.parent), "-o", str(exe), str(src)], check=True)
    return exe


def _run(prog, *args):
    return subprocess.run([str(prog), *map(str, args)], capture_output=True, text=True, check=True).stdout.split()


# --- roaming (tally#1: Poprad 12.12.2026, -75..-77 dBm on the satellites, -65 on the main AP) ----------

@pytest.mark.parametrize("cur, scan, want", [
    (-77, [(-65, 2, 1)], 0),                       # the Poprad case: 12 dB better on the main AP -> move
    (-77, [(-70, 2, 1)], -1),                      # only 7 dB better: stay (no hopping on a small difference)
    (-77, [(-69, 2, 1)], 0),                       # exactly 8 dB: move
    (-65, [(-40, 2, 1)], -1),                      # not weak: stay however strong the other one is
    (-70, [(-50, 2, 1)], -1),                      # -70 is the edge: not weak yet
    (-77, [(-50, 2, 0)], -1),                      # another WiFi: never
    (-77, [(-50, 1, 1)], -1),                      # the AP it is on (the same BSSID): never
    (-80, [(-70, 2, 1), (-60, 3, 1), (-55, 4, 0)], 1),  # the strongest of its own WiFi
    (0, [(-40, 2, 1)], -1),                        # no reading
    (-80, [], -1),
])
def test_roam_pick(prog, cur, scan, want):
    args = [cur, 1] + [x for ap in scan for x in ap]
    assert int(_run(prog, "r", *args)[0]) == want


# --- the heat guard (tally#2) ---------------------------------------------------------------------------

@pytest.mark.parametrize("temp, cap, step", [
    (45, 24, 0), (69.9, 24, 0), (70, 12, 1), (79, 12, 1), (80, 6, 2), (95, 6, 2), (-273, 24, 0),
])
def test_heat_cap_steps_down_and_never_goes_dark(prog, temp, cap, step):
    assert _run(prog, "h", 24, 0, temp) == [str(cap), str(step)]


def test_heat_cap_never_below_the_floor_and_never_above_the_cap(prog):
    assert _run(prog, "h", 255, 0, 85) == ["63", "2"]     # the ESP8266 cap would quarter, not vanish
    assert _run(prog, "h", 4, 0, 85) == ["4", "2"]        # a cap already under the floor stays as it is
    for t in range(-40, 120, 5):
        cap = int(_run(prog, "h", 24, 0, t)[0])
        assert 6 <= cap <= 24, (t, cap)


def test_heat_steps_back_only_3_c_below_the_threshold(prog):
    """review 15.12.2026: a chip sitting at 70 C must not flip the brightness every 10 s."""
    assert _run(prog, "h", 24, 0, 70, 69, 68, 70, 68)[1] == "1"     # stays warm around 70
    assert _run(prog, "h", 24, 0, 70, 66.9)[1] == "0"               # cool again below 67
    assert _run(prog, "h", 24, 0, 80, 78, 77.5)[1] == "2"           # stays hot down to 77
    assert _run(prog, "h", 24, 0, 80, 76)[1] == "1"                 # hot -> warm below 77
    assert _run(prog, "h", 24, 0, 85, 60) == ["24", "0"]            # a big drop goes straight to cool


def test_no_reading_keeps_the_step(prog):
    """A NAN (the esp32 sensor failing) or the -273 sentinel never moves the cap; NAN once read as hot."""
    assert _run(prog, "h", 24, 0, "nan") == ["24", "0"]
    assert _run(prog, "h", 24, 0, 75, "nan", -273) == ["12", "1"]


# --- the sketch wiring ----------------------------------------------------------------------------------

def _code():
    return "\n".join(line.split("//", 1)[0] for line in SKETCH.read_text().splitlines())


def _fn(s, sig):
    start = s.index(sig)
    depth = 0
    for i in range(s.index("{", start), len(s)):
        depth += {"{": 1, "}": -1}.get(s[i], 0)
        if depth == 0:
            return s[start:i + 1]
    raise AssertionError(sig)


def test_the_brightness_follows_the_heat_cap():
    s = _code()
    assert "(lumi * heat_cap) / 255" in _fn(s, "uint8_t cappedBrightness(")
    guard = _fn(s, "void heatGuard(")
    assert "[heat]" in guard
    assert "#if LED_MATRIX" in guard          # the ESP8266 has no sensor: its cap never moves
    assert "signal_color = 1;" in guard       # redrawn at the new brightness


def test_the_link_tick_reports_and_guards_every_10_s():
    loop = _fn(_code(), "void loop(")
    tick = loop[loop.index("lastLinkLog = currentMillis;"):loop.index("roamCheck(currentMillis);")]
    assert "heatGuard(temp_c);" in tick and "sendLink(temp_c);" in tick
    send = _fn(_code(), "void sendLink(")
    assert "if (!io_status) return;" in send              # only to a connected relay
    assert '"LINK rssi="' in send and '" temp="' in send


def test_roaming_scans_only_a_weak_link_with_the_radio_on_off_air_and_not_too_often():
    roam = _fn(_code(), "void roamCheck(")
    start = roam[:roam.index("WiFi.scanNetworks(true);")]
    for guard in ("wifi_off", "WiFi.status() != WL_CONNECTED", "rssi >= TALLY_ROAM_WEAK_DBM", "roam_wait_ms",
                  "onAir()"):
        assert guard in start, guard
    assert re.search(r"#define ROAM_SCAN_EVERY_MS 60000", _code())
    # review 15.12.2026: no better AP -> wait 10 min, not 1 (each scan leaves the channel for seconds)
    assert re.search(r"#define ROAM_STAY_BACKOFF_MS 600000", _code())
    assert "roam_wait_ms = ROAM_STAY_BACKOFF_MS;" in roam
    finish = roam[roam.index("WiFi.scanComplete()"):]
    assert "tally_roam_pick(" in finish
    assert finish.count("WiFi.scanDelete();") >= 3           # the scan memory is freed on every path


def test_on_air_means_program_or_preview_on_this_light():
    assert "return tally_id != 0 && (pgm == tally_id || pvw == tally_id);" in _fn(_code(), "bool onAir(")


def test_a_scan_that_never_ends_is_dropped():
    """ESP8266: a radio switched off mid-scan may never call the scan-done callback."""
    roam = _fn(_code(), "void roamCheck(")
    head = roam[:roam.index("WiFi.scanComplete()")]
    assert "ROAM_SCAN_TIMEOUT_MS" in head and "WiFi.scanDelete();" in head and "roam_scanning = false;" in head
    assert re.search(r"#define ROAM_SCAN_TIMEOUT_MS 15000", _code())


def test_the_roam_reads_the_whole_scan_and_only_its_own_wifi():
    """More than 16 networks around: the rig's AP may be entry 20 (review 15.12.2026)."""
    finish = _fn(_code(), "void roamCheck(")
    loop = finish[finish.index("for (int i = 0; i < n"):]
    assert "WiFi.SSID(i) != ssid" in loop[:400] and "count < ROAM_MAX_APS" in loop[:400]


def test_the_current_bssid_is_null_checked():
    finish = _fn(_code(), "void roamCheck(")
    assert "const uint8_t *now_bssid = WiFi.BSSID();" in finish and "if (now_bssid == NULL)" in finish


def test_a_roam_drops_the_link_first_and_unpins_when_the_ap_is_gone():
    """review 15.12.2026: begin() with a BSSID pins the station to that AP; auto-reconnect then never tries
    another. A roam disconnects first (like SET-WIFI), and 15 s without a link after it join the WiFi
    without a BSSID again."""
    s = _code()
    roam = _fn(s, "void roamCheck(")
    move = roam[roam.index("[roam] moving"):]
    assert move.index("WiFi.disconnect();") < move.index("WiFi.begin(wifi_ssid, wifi_pass, ch, target);")
    assert "roam_pinned_at = now;" in move
    unpin = _fn(s, "void roamUnpin(")
    assert "ROAM_UNPIN_AFTER_MS" in unpin and "WiFi.begin(wifi_ssid, wifi_pass);" in unpin
    assert "WiFi.status() == WL_CONNECTED" in unpin and "wifi_off" in unpin
    assert re.search(r"#define ROAM_UNPIN_AFTER_MS 15000", s)
    assert "roamUnpin(currentMillis);" in _fn(s, "void loop(")


def test_the_heat_guard_uses_the_step_with_hysteresis():
    guard = _fn(_code(), "void heatGuard(")
    assert "tally_heat_step_next(heat_step, temp_c)" in guard and "tally_heat_cap_at(BRIGHTNESS_CAP, step)" in guard


def test_the_s3_joins_the_strongest_ap_at_the_start():
    station = _fn(_code(), "void wifiStation(")
    s3 = station[station.index("#else"):station.index("#endif")]
    assert "WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);" in s3
    assert "WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);" in s3
    assert s3.index("setSortMethod") < station.index("WiFi.begin(") or "WiFi.begin(" not in s3


def test_the_build_copies_the_roam_header():
    assert '"$here/WsTally/tally_roam.h"' in (REPO / "tally/esp/build-firmware.sh").read_text()


# --- strih-tally keeps the LINK per light, never relays it ----------------------------------------------

@pytest.mark.parametrize("text, want", [
    ("LINK rssi=-62 temp=48", {"rssi_dbm": -62, "temp_c": 48}),
    ("LINK rssi=-77", {"rssi_dbm": -77}),
    ("LINK rssi=5 temp=900", {}),                  # out of range: left out
    ("LINK rssi=abc temp=", {}),
    ("LINK rssi=-60 extra=1 temp=50", {"rssi_dbm": -60, "temp_c": 50}),
])
def test_parse_link(text, want):
    assert decision.parse_link(text) == want


def test_a_join_again_on_the_same_connection_keeps_the_link_report():
    """The firmware re-sends JOIN after SET-ID: the last LINK stays shown (review 15.12.2026)."""
    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        srv = await t.start_server("127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}/") as a:
            await a.send("JOIN ESP-D40592-3 id=3 src=nvs fw=12 board=esp32s3 letter=B")
            await a.send("LINK rssi=-71 temp=60")
            await a.send("JOIN ESP-D40592-5 id=5 src=nvs fw=12 board=esp32s3 letter=B")
            for _ in range(50):
                links = {lk["id"]: lk for lk in t.contract_status()["links"]}
                if "ESP-D40592-5" in links:
                    break
                await asyncio.sleep(0.02)
            assert links["ESP-D40592-5"]["rssi_dbm"] == -71 and links["ESP-D40592-5"]["temp_c"] == 60
        await t.close()
    asyncio.run(go())


def test_a_lights_link_shows_in_the_status_and_reaches_no_other_light():
    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        srv = await t.start_server("127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}/") as a, connect(f"ws://127.0.0.1:{port}/") as b:
            await a.send("JOIN ESP-D40592-3 id=3 src=nvs fw=12 board=esp32s3 letter=B")
            await b.send("JOIN ESP-61BC67-6 id=6 src=dip fw=12 board=esp8266")
            await a.send("LINK rssi=-77 temp=71")
            await b.send("LINK rssi=-65")
            for _ in range(50):
                links = {lk["id"]: lk for lk in t.contract_status()["links"]}
                if links.get("ESP-D40592-3", {}).get("temp_c") == 71 and links.get("ESP-61BC67-6", {}).get("rssi_dbm"):
                    break
                await asyncio.sleep(0.02)
            assert links["ESP-D40592-3"]["rssi_dbm"] == -77 and links["ESP-D40592-3"]["temp_c"] == 71
            assert links["ESP-61BC67-6"]["rssi_dbm"] == -65 and links["ESP-61BC67-6"]["temp_c"] is None
            # b got a's JOIN relayed, never a's LINK
            got = []
            try:
                while True:
                    got.append(await asyncio.wait_for(b.recv(), 0.3))
            except asyncio.TimeoutError:
                pass
            assert not any(m.startswith("LINK") for m in got), got
            assert any(m.startswith("JOIN ESP-D40592-3") for m in got), got
        await t.close()
    asyncio.run(go())

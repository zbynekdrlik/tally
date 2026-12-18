"""tally#9 (v16): a light remembers several WiFi networks and joins the best known one.

tally/esp/WsTally/tally_nets.h is pure C: compiled here on the host as C and as C++ (the Arduino build
compiles it as C++), so the front insert / dedupe / drop, the EEPROM slot offsets and the join choice are
proven without a board. The sketch wiring is read from its source (the CI build compiles all three
boards). All SSIDs and passwords here are fake.
"""
import re
import subprocess
from pathlib import Path

import pytest

from test_tally_two_boards_firmware_1587 import _code, _fn

REPO = Path(__file__).resolve().parents[2]
HDR = REPO / "tally/esp/WsTally"
SRC = r"""
#include <stdio.h>
#include <string.h>
#include "tally_nets.h"

static tally_net nets[TALLY_NETS_MAX];
static int n = 0;

static void put(const char *ssid, const char *pass) {
  int r = tally_nets_put(nets, &n, TALLY_NETS_MAX, ssid, strlen(ssid), pass, strlen(pass));
  printf("put %s/%s -> %d n=%d [", ssid, pass, r, n);
  for (int i = 0; i < n; i++) printf("%s%s/%s", i ? " " : "", nets[i].ssid, nets[i].pass);
  printf("]\n");
}

int main(void) {
  printf("max %d ee_size %d end %d\n", TALLY_NETS_MAX, TALLY_NET_EE_SIZE, TALLY_NET_EE_END);
  for (int k = 0; k < TALLY_NETS_MAX; k++)
    printf("slot %d %d %d %d\n", k, tally_net_ee_base(k), tally_net_ee_ssid(k), tally_net_ee_pass(k));

  put("rig", "old");
  put("rig", "old");          /* the front again: unchanged */
  put("rig", "new");          /* same SSID, new password: both kept, the new one first */
  put("rig", "old");          /* stored further back: moved to the front, nothing dropped */
  put("venue", "pw");         /* a third network */
  put("other", "x");          /* a fourth: the oldest drops */
  put("rig", "new");          /* the last one again: moved to the front */
  put("open", "");            /* an open network (no password) is fine */

  /* a SET-WIFI with the SSID not NUL-terminated (the TAB follows it on the USB line) */
  const char *line = "tab-ssid\tsecret";
  const char *tab = strchr(line, '\t');
  int r = tally_nets_put(nets, &n, TALLY_NETS_MAX, line, (size_t)(tab - line), tab + 1, strlen(tab + 1));
  printf("tab %d front %s/%s n=%d\n", r, nets[0].ssid, nets[0].pass, n);

  char s32[33], s33[34], p64[65], p65[66];
  memset(s32, 's', 32); s32[32] = 0;
  memset(s33, 's', 33); s33[33] = 0;
  memset(p64, 'p', 64); p64[64] = 0;
  memset(p65, 'p', 65); p65[65] = 0;
  tally_net big[TALLY_NETS_MAX];
  int bn = 0;
  printf("len empty %d\n", tally_nets_put(big, &bn, TALLY_NETS_MAX, "", 0, "p", 1));
  printf("len s33 %d\n", tally_nets_put(big, &bn, TALLY_NETS_MAX, s33, 33, "p", 1));
  printf("len p65 %d\n", tally_nets_put(big, &bn, TALLY_NETS_MAX, "s", 1, p65, 65));
  int rmax = tally_nets_put(big, &bn, TALLY_NETS_MAX, s32, 32, p64, 64);
  printf("len max %d n=%d ssidlen=%d passlen=%d\n", rmax, bn, (int)strlen(big[0].ssid), (int)strlen(big[0].pass));

  /* the pick: fewest failed tries, then the most recent; only the seen ones */
  tally_net p[3];
  memset(p, 0, sizeof p);
  strcpy(p[0].ssid, "rig"); strcpy(p[1].ssid, "rig"); strcpy(p[2].ssid, "venue");
  uint8_t fails[3] = {0, 0, 0};
  printf("pick all-null %d\n", tally_nets_pick(3, fails, NULL));
  fails[0] = 1;
  printf("pick front-failed %d\n", tally_nets_pick(3, fails, NULL));
  fails[1] = 1;
  printf("pick both-rig-failed %d\n", tally_nets_pick(3, fails, NULL));
  fails[2] = 1;
  printf("pick all-failed-once %d\n", tally_nets_pick(3, fails, NULL));
  uint8_t seen[3] = {0, 0, 0};
  printf("pick none-seen %d\n", tally_nets_pick(3, fails, seen));
  tally_nets_mark_seen(p, 3, "neighbour", seen);
  printf("seen neighbour %d%d%d\n", seen[0], seen[1], seen[2]);
  tally_nets_mark_seen(p, 3, "rig", seen);
  printf("seen rig %d%d%d\n", seen[0], seen[1], seen[2]);
  fails[2] = 0;
  printf("pick venue-unseen %d\n", tally_nets_pick(3, fails, seen));
  tally_nets_mark_seen(p, 3, "venue", seen);
  printf("pick venue-seen %d\n", tally_nets_pick(3, fails, seen));
  printf("pick zero %d\n", tally_nets_pick(0, fails, NULL));
  return 0;
}
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    d = tmp_path_factory.mktemp("nets")
    res = []
    for cc, name in (("gcc", "t.c"), ("g++", "t.cpp")):
        (d / name).write_text(SRC)
        subprocess.run([cc, "-Wall", "-Wextra", "-Werror", "-I", str(HDR), "-o", str(d / cc), str(d / name)],
                       check=True)
        res.append(subprocess.run([str(d / cc)], check=True, capture_output=True, text=True).stdout)
    assert res[0] == res[1]
    return res[0]


def _line(out, prefix):
    return next(line for line in out.splitlines() if line.startswith(prefix))


def test_slot_0_keeps_the_v2_bytes_and_the_others_follow_the_letter(out):
    # slot 0 = magic [1], SSID [2..34], password [35..99]: a light updated over the air keeps its WiFi
    assert "slot 0 1 2 35" in out
    # slots 1 and 2 after the v5 letter byte (169), same 99-byte shape, no overlap with OTA / id / letter
    assert "slot 1 170 171 204" in out
    assert "slot 2 269 270 303" in out
    assert "max 3 ee_size 99 end 368" in out


def test_set_wifi_puts_the_network_first_and_keeps_the_older_ones(out):
    puts = [line for line in out.splitlines() if line.startswith("put ")]
    assert puts == [
        "put rig/old -> 1 n=1 [rig/old]",
        "put rig/old -> 0 n=1 [rig/old]",                              # unchanged: no EEPROM write
        "put rig/new -> 1 n=2 [rig/new rig/old]",                      # the password change keeps the old one
        "put rig/old -> 1 n=2 [rig/old rig/new]",                      # moved, not duplicated
        "put venue/pw -> 1 n=3 [venue/pw rig/old rig/new]",
        "put other/x -> 1 n=3 [other/x venue/pw rig/old]",             # the oldest (rig/new) dropped
        "put rig/new -> 1 n=3 [rig/new other/x venue/pw]",
        "put open/ -> 1 n=3 [open/ rig/new other/x]",
    ]


def test_set_wifi_takes_the_ssid_up_to_the_tab(out):
    assert "tab 1 front tab-ssid/secret n=3" in out


def test_out_of_range_lengths_are_refused_and_the_limits_fit(out):
    assert "len empty -1" in out and "len s33 -1" in out and "len p65 -1" in out
    assert "len max 1 n=1 ssidlen=32 passlen=64" in out


def test_the_pick_prefers_fewest_failures_then_the_most_recent(out):
    assert "pick all-null 0" in out              # nothing failed: the most recent
    assert "pick front-failed 1" in out          # the new password failed: the older entry of the same SSID
    assert "pick both-rig-failed 2" in out
    assert "pick all-failed-once 0" in out       # a tie again: the most recent
    assert "pick zero -1" in out


def test_the_pick_takes_only_networks_the_scan_saw(out):
    assert "pick none-seen -1" in out
    assert "seen neighbour 000" in out
    assert "seen rig 110" in out                 # both entries of the SSID (old + new password)
    assert "pick venue-unseen 0" in out          # venue has no failure but is not in the scan
    assert "pick venue-seen 2" in out


def test_the_sketch_stores_every_slot_and_reads_them_most_recent_first():
    s = _code()
    assert '#include "tally_nets.h"' in s
    assert "#define EEPROM_SIZE TALLY_NET_EE_END" in s
    load = _fn(s, "void loadWifi(")
    assert "for (int k = 0; k < TALLY_NETS_MAX; k++)" in load
    assert "EEPROM.read(tally_net_ee_base(k)) != WIFI_MAGIC" in load
    assert "if (net->ssid[0]) nets_n++;" in load                     # a slot with an empty SSID is skipped
    assert load.index("WIFI_SSID[0]") > load.index("for (int k")     # the dev default only when none stored
    assert load.index("useNet(0);") > load.index("WIFI_SSID[0]")      # the front is the network in use
    save = _fn(s, "void saveWifi(")
    assert "used ? WIFI_MAGIC : 0" in save and save.count("EEPROM.commit();") == 1


def test_set_wifi_goes_through_the_front_insert_and_resets_the_tries():
    sw = _fn(_code(), "void setWifi(")
    put = sw.index("tally_nets_put(nets, &nets_n, TALLY_NETS_MAX, arg, sl, tab + 1, pl)")
    assert put < sw.index("WIFI-SET ok (unchanged)") < sw.index("saveWifi();")
    assert "put == 0 && EEPROM.read(EE_WIFI_MAGIC) == WIFI_MAGIC" in sw
    save = sw.index("saveWifi();")
    assert save < sw.index("memset(net_fails, 0, sizeof net_fails);") < sw.index("useNet(0);")
    assert sw.index("useNet(0);") < sw.index("if (!wifi_off) {")   # radio off: only stored (v11 rule)


def test_join_check_falls_back_only_with_two_networks_and_never_with_the_radio_off():
    s = _code()
    assert "#define JOIN_TRY_MS 20000" in s and "#define JOIN_SCAN_TIMEOUT_MS 15000" in s
    jc = _fn(s, "void joinCheck(")
    assert jc.index("if (wifi_off || nets_n == 0)") < jc.index("WiFi.status() == WL_CONNECTED")
    assert "net_fails[net_cur] = 0;" in jc                           # a link clears the network's tries
    single = jc.index("if (nets_n < 2)")
    assert jc.index("JOIN_TRY_MS) return;") < single < jc.index("WiFi.scanNetworks(true);")
    assert jc.index("if (roam_scanning) return;") < jc.index("WiFi.scanNetworks(true);")
    assert jc.index("net_fails[net_cur]++") < jc.index("WiFi.scanNetworks(true);")
    assert jc.index("WiFi.disconnect();") < jc.index("WiFi.scanNetworks(true);")
    scan = jc[jc.index("if (join_scanning) {\n    int n"):]
    assert "tally_nets_mark_seen(nets, nets_n, WiFi.SSID(j).c_str(), seen);" in scan
    assert "WiFi.scanDelete();" in scan                               # the scan is freed on every path
    assert "tally_nets_pick(nets_n, net_fails, n >= 0 ? seen : NULL)" in scan
    assert "tally_nets_pick(nets_n, net_fails, NULL)" in scan         # none seen: try them anyway
    join = _fn(s, "void joinNet(")
    assert "useNet(k);" in join and "roam_pinned = false;" in join and "join_at = now;" in join
    assert join.index("WiFi.disconnect();") < join.index("WiFi.begin(wifi_ssid, wifi_pass);")
    loop = _fn(s, "void loop(")
    assert loop.index("roamUnpin(currentMillis);") < loop.index("joinCheck(currentMillis);")


def test_roam_and_join_never_scan_at_the_same_time_and_share_the_timer():
    s = _code()
    roam = _fn(s, "void roamCheck(")
    assert "if (wifi_off || join_scanning || WiFi.status() != WL_CONNECTED" in roam
    assert "join_at = now;" in _fn(s, "void roamUnpin(")
    assert "join_at = millis();" in _fn(s, "void wifiStation(")
    assert "join_at = millis();" in _fn(s, "void setWifi(")


def test_no_password_in_the_join_logs():
    s = _code()
    for sig in ("void joinCheck(", "void joinNet(", "void loadWifi(", "void saveWifi(", "void useNet("):
        body = _fn(s, sig)
        for call in re.findall(r"USE_SERIAL\.printf\((.*?)\);", body, re.S):
            assert "pass" not in call, (sig, call)


def test_the_version_is_16_and_the_build_ships_the_header():
    assert re.search(r"#define FW_VERSION (\d+)", _code()).group(1) == "16"
    assert (REPO / "tally/esp/FIRMWARE_VERSION").read_text().strip() == "16"
    assert '"$here/WsTally/tally_nets.h"' in (REPO / "tally/esp/build-firmware.sh").read_text()

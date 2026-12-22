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


JOIN_SRC = r"""
#include <stdio.h>
#include "tally_nets.h"

static tally_join j;
static void st(const char *label, uint32_t now, int idle, int conn, int hold, int n, int scan) {
  unsigned a = tally_join_step(&j, now, idle, conn, hold, n, scan);
  printf("%s %u scanning=%d\n", label, a, j.scanning);
}

int main(void) {
  /* one network: no fallback, ever (auto-reconnect retries it) */
  tally_join_begun(&j, 0);
  st("one-19999", 19999, 0, 0, 0, 1, -2);
  st("one-20000", 20000, 0, 0, 0, 1, -2);
  st("one-60000", 60000, 0, 0, 0, 1, -2);

  /* two networks: 20 s without a link = a failed try + a scan; a scan result = a pick */
  j = (tally_join){0}; tally_join_begun(&j, 1000);
  st("two-20999", 20999, 0, 0, 0, 2, -2);
  st("two-21000", 21000, 0, 0, 0, 2, -2);
  st("two-running", 25000, 0, 0, 0, 2, -1);
  st("two-result", 26000, 0, 0, 0, 2, 3);
  tally_join_begun(&j, 26000); /* the sketch's joinNet() after the pick */
  st("two-after", 45999, 0, 0, 0, 2, -2);
  st("two-next-try", 46000, 0, 0, 0, 2, -2);

  /* a scan with no result in 15 s is dropped: pick without it */
  j = (tally_join){0}; tally_join_begun(&j, 0);
  st("to-start", 20000, 0, 0, 0, 3, -2);
  st("to-35000", 35000, 0, 0, 0, 3, -1);
  st("to-35001", 35001, 0, 0, 0, 3, -1);

  /* a failed scan: pick at once */
  j = (tally_join){0}; tally_join_begun(&j, 0);
  st("fail-start", 20000, 0, 0, 0, 2, -2);
  st("fail-scan", 20001, 0, 0, 0, 2, -2);

  /* the link: LINKED once; when it falls the try counts from the last moment it was up */
  j = (tally_join){0}; tally_join_begun(&j, 0);
  st("link-up", 5000, 0, 1, 0, 2, -2);
  st("link-still", 9000, 0, 1, 0, 2, -2);
  st("link-fell", 9001, 0, 0, 0, 2, -2);
  st("link-28999", 28999, 0, 0, 0, 2, -2);
  st("link-29000", 29000, 0, 0, 0, 2, -2);
  st("link-during-scan", 30000, 0, 1, 0, 2, -1);

  /* hold (USB active or a roam scan): no new scan until it clears */
  j = (tally_join){0}; tally_join_begun(&j, 0);
  st("hold-20000", 20000, 0, 0, 1, 2, -2);
  st("hold-50000", 50000, 0, 0, 1, 2, -2);
  st("hold-cleared", 50001, 0, 0, 0, 2, -2);

  /* idle (radio off for a cambox, or nothing stored): a scan in flight is cancelled, the timer restarts */
  st("idle-cancel", 51000, 1, 0, 0, 2, -1);
  st("idle-again", 52000, 1, 0, 0, 2, -2);
  st("idle-over-19999", 71999, 0, 0, 0, 2, -2);
  st("idle-over-20000", 72000, 0, 0, 0, 2, -2);

  /* a begin() while linked logs no false link-up (the old association may still read connected) */
  j = (tally_join){0}; tally_join_begun(&j, 0);
  st("begun-up", 1000, 0, 1, 0, 2, -2);
  tally_join_begun(&j, 2000);
  st("begun-still-up", 2001, 0, 1, 0, 2, -2);
  st("begun-dropped", 2500, 0, 0, 0, 2, -2);
  st("begun-new-link", 4000, 0, 1, 0, 2, -2);
  /* the radio off for a cambox and back on: a new link-up */
  st("radio-off", 5000, 1, 0, 0, 2, -2);
  st("radio-on-linked", 9000, 0, 1, 0, 2, -2);

  /* SET-WIFI cancels a join scan in flight; nothing to cancel = no action */
  j = (tally_join){0}; tally_join_begun(&j, 0);
  st("cancel-start", 20000, 0, 0, 0, 2, -2);
  unsigned c1 = tally_join_cancel(&j);
  printf("cancel-inflight %u scanning=%d\n", c1, j.scanning);
  unsigned c2 = tally_join_cancel(&j);
  printf("cancel-none %u scanning=%d\n", c2, j.scanning);
  tally_join_begun(&j, 21000);
  st("cancel-after-19999", 40999, 0, 0, 0, 2, -1);
  st("cancel-after-20000", 41000, 0, 0, 0, 2, -1);

  /* millis() rollover */
  j = (tally_join){0}; tally_join_begun(&j, 0xFFFFF000u);
  st("wrap-early", 0x00003000u, 0, 0, 0, 2, -2);
  st("wrap-due", 0xFFFFF000u + 20000u, 0, 0, 0, 2, -2);

  /* loop() took `now` before wifiStation() stored a millis() a few ms later: not due, then 20 s as ever */
  j = (tally_join){0}; tally_join_begun(&j, 50007);
  st("later-same-pass", 50000, 0, 0, 0, 2, -2);
  st("later-19999", 70006, 0, 0, 0, 2, -2);
  st("later-20000", 70007, 0, 0, 0, 2, -2);
  printf("acts %u %u %u %u %u\n", TALLY_JOIN_CANCEL_SCAN, TALLY_JOIN_LINKED, TALLY_JOIN_FAILED,
         TALLY_JOIN_START_SCAN, TALLY_JOIN_PICK);
  return 0;
}
"""


@pytest.fixture(scope="module")
def join_out(tmp_path_factory):
    d = tmp_path_factory.mktemp("join")
    res = []
    for cc, name in (("gcc", "j.c"), ("g++", "j.cpp")):
        src = JOIN_SRC if cc == "gcc" else JOIN_SRC.replace("(tally_join){0}", "tally_join{}")
        (d / name).write_text(src)
        subprocess.run([cc, "-Wall", "-Wextra", "-Werror", "-I", str(HDR), "-o", str(d / cc), str(d / name)],
                       check=True)
        res.append(subprocess.run([str(d / cc)], check=True, capture_output=True, text=True).stdout)
    assert res[0] == res[1]
    return dict(line.split(" ", 1) for line in res[0].splitlines())


CANCEL, LINKED, FAILED, START, PICK = 1, 2, 4, 8, 16


def test_the_join_actions_are_distinct_bits(join_out):
    assert join_out["acts"] == f"{CANCEL} {LINKED} {FAILED} {START} {PICK}"


def test_one_stored_network_never_falls_back(join_out):
    assert join_out["one-19999"] == join_out["one-20000"] == join_out["one-60000"] == "0 scanning=0"


def test_twenty_seconds_without_a_link_scan_then_pick(join_out):
    assert join_out["two-20999"] == "0 scanning=0"
    assert join_out["two-21000"] == f"{FAILED | START} scanning=1"
    assert join_out["two-running"] == "0 scanning=1"
    assert join_out["two-result"] == f"{PICK} scanning=0"
    assert join_out["two-after"] == "0 scanning=0"     # the picked network gets its own 20 s
    assert join_out["two-next-try"] == f"{FAILED | START} scanning=1"


def test_a_scan_without_a_result_is_dropped_after_15_s(join_out):
    assert join_out["to-start"] == f"{FAILED | START} scanning=1"
    assert join_out["to-35000"] == "0 scanning=1"
    assert join_out["to-35001"] == f"{PICK} scanning=0"
    assert join_out["fail-scan"] == f"{PICK} scanning=0"   # a failed scan (-2): pick at once


def test_the_link_is_reported_once_and_its_loss_starts_the_try(join_out):
    assert join_out["link-up"] == f"{LINKED} scanning=0"
    assert join_out["link-still"] == "0 scanning=0"
    assert join_out["link-fell"] == "0 scanning=0"
    assert join_out["link-28999"] == "0 scanning=0"
    assert join_out["link-29000"] == f"{FAILED | START} scanning=1"
    assert join_out["link-during-scan"] == f"{CANCEL | LINKED} scanning=0"


def test_no_scan_while_held_by_usb_or_a_roam_scan(join_out):
    assert join_out["hold-20000"] == join_out["hold-50000"] == "0 scanning=0"
    assert join_out["hold-cleared"] == f"{FAILED | START} scanning=1"


def test_the_radio_off_cancels_the_scan_and_restarts_the_timer(join_out):
    assert join_out["idle-cancel"] == f"{CANCEL} scanning=0"
    assert join_out["idle-again"] == "0 scanning=0"
    assert join_out["idle-over-19999"] == "0 scanning=0"
    assert join_out["idle-over-20000"] == f"{FAILED | START} scanning=1"


def test_a_begin_while_linked_logs_no_false_link_up_and_a_new_link_does(join_out):
    assert join_out["begun-up"] == f"{LINKED} scanning=0"
    assert join_out["begun-still-up"] == "0 scanning=0"     # review: no false "linked on <new ssid>"
    assert join_out["begun-dropped"] == "0 scanning=0"
    assert join_out["begun-new-link"] == f"{LINKED} scanning=0"
    assert join_out["radio-off"] == "0 scanning=0"
    assert join_out["radio-on-linked"] == f"{LINKED} scanning=0"


def test_set_wifi_cancels_a_join_scan_in_flight(join_out):
    assert join_out["cancel-start"] == f"{FAILED | START} scanning=1"
    assert join_out["cancel-inflight"] == f"{CANCEL} scanning=0"
    assert join_out["cancel-none"] == "0 scanning=0"
    # the stale scan result (-1 = "still running") is never picked: the new network gets its 20 s
    assert join_out["cancel-after-19999"] == "0 scanning=0"
    assert join_out["cancel-after-20000"] == f"{FAILED | START} scanning=1"


def test_the_join_timer_survives_the_millis_rollover(join_out):
    assert join_out["wrap-early"] == "0 scanning=0"
    assert join_out["wrap-due"] == f"{FAILED | START} scanning=1"


def test_a_begin_later_than_the_loops_now_is_not_a_failed_try(join_out):
    """Light C, 22.12.2026: USB silent -> radio on -> "no link 20 s" in the same second."""
    assert join_out["later-same-pass"] == "0 scanning=0"
    assert join_out["later-19999"] == "0 scanning=0"
    assert join_out["later-20000"] == f"{FAILED | START} scanning=1"


def test_join_check_carries_out_the_step_in_order():
    s = _code()
    jc = _fn(s, "void joinCheck(")
    assert "int scan_n = scanning ? WiFi.scanComplete() : -2;" in jc
    assert ("tally_join_step(&join, (uint32_t)now, wifi_off || nets_n == 0, WiFi.status() == WL_CONNECTED,\n"
            "                                 usb_active || roam_scanning, nets_n, scan_n)") in jc
    order = [jc.index(f"act & {a}") for a in ("TALLY_JOIN_CANCEL_SCAN", "TALLY_JOIN_LINKED", "TALLY_JOIN_FAILED",
                                              "TALLY_JOIN_START_SCAN", "TALLY_JOIN_PICK")]
    assert order == sorted(order)
    linked = jc[jc.index("act & TALLY_JOIN_LINKED"):jc.index("act & TALLY_JOIN_FAILED")]
    assert "net_fails[net_cur] = 0;" in linked and "linked on %s" in linked
    assert "net_fails[net_cur]++" in jc[jc.index("act & TALLY_JOIN_FAILED"):jc.index("act & TALLY_JOIN_START_SCAN")]
    start = jc[jc.index("act & TALLY_JOIN_START_SCAN"):jc.index("act & TALLY_JOIN_PICK")]
    assert start.index("WiFi.disconnect();") < start.index("WiFi.scanNetworks(true);")
    pick = jc[jc.index("act & TALLY_JOIN_PICK"):]
    assert "tally_nets_mark_seen(nets, nets_n, WiFi.SSID(j).c_str(), seen);" in pick
    assert pick.index("tally_nets_mark_seen") < pick.index("WiFi.scanDelete();") < pick.index("joinNet(pick, now);")
    assert "tally_nets_pick(nets_n, net_fails, scan_n >= 0 ? seen : NULL)" in pick
    assert "tally_nets_pick(nets_n, net_fails, NULL)" in pick          # none seen: try them anyway
    join = _fn(s, "void joinNet(")
    assert "useNet(k);" in join and "roam_pinned = false;" in join and "tally_join_begun(&join, now);" in join
    assert join.index("WiFi.disconnect();") < join.index("WiFi.begin(wifi_ssid, wifi_pass);")
    loop = _fn(s, "void loop(")
    assert loop.index("roamUnpin(currentMillis);") < loop.index("joinCheck(usb_active, currentMillis);")


def test_roam_and_join_never_scan_at_the_same_time_and_share_the_timer():
    s = _code()
    roam = _fn(s, "void roamCheck(")
    # review: no roam scan while USB is active (an ESP8266 scan cut by the radio-off can stay stuck)
    assert "if (wifi_off || usbActive(now) || join.scanning || WiFi.status() != WL_CONNECTED" in roam
    assert "tally_join_begun(&join, now);" in _fn(s, "void roamUnpin(")
    assert "tally_join_begun(&join, millis());" in _fn(s, "void wifiStation(")
    sw = _fn(s, "void setWifi(")
    radio_on = sw[sw.index("if (!wifi_off) {"):]
    # review: a SET-WIFI drops a join scan in flight, so its result cannot move the light off the new network
    assert "if (tally_join_cancel(&join) & TALLY_JOIN_CANCEL_SCAN) WiFi.scanDelete();" in radio_on
    assert radio_on.index("tally_join_cancel(&join)") < radio_on.index("WiFi.begin(")
    assert radio_on.index("WiFi.begin(") < radio_on.index("tally_join_begun(&join, millis());")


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

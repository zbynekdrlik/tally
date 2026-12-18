"""issue 1417: the tally firmware lives in the repo without the venue WiFi credentials."""
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
INO = REPO / "tally/esp/WsTally/WsTally.ino"


def test_firmware_is_in_the_repo():
    s = INO.read_text()
    # issue 1578: ONE firmware for both venues: tally.lan is the strih of the venue on both routers
    # (SNV -> strih-snv, PP -> strih-pp); mDNS atemrpi.local is not resolved by every build
    assert '#define HOST "tally.lan"' in s
    assert "#define PORT 9240" in s
    # issue 1578 v3: the JOIN carries id / src / fw after the hostname (joinText())
    assert "String message = joinText();" in s and '"JOIN " + hostname + " id="' in s


def test_firmware_reads_credentials_from_secrets_h():
    s = INO.read_text()
    assert '#include "secrets.h"' in s
    assert re.search(r'^\s*#define\s+(SSID|PASS)\s+"', s, re.M) is None
    # issue 1578 v2: the WiFi comes from EEPROM (SET-WIFI over USB); secrets.h is only a dev default
    # tally#9 (v16): the dev default is the one stored network when EEPROM holds none
    assert "strncpy(nets[0].ssid, WIFI_SSID, EE_SSID_MAX);" in s
    assert "WiFi.begin(wifi_ssid, wifi_pass);" in s


def test_secrets_h_is_ignored_and_the_example_is_not():
    ign = subprocess.run(["git", "check-ignore", "tally/esp/WsTally/secrets.h"], cwd=REPO)
    assert ign.returncode == 0
    ex = subprocess.run(["git", "check-ignore", "tally/esp/WsTally/secrets.h.example"], cwd=REPO)
    assert ex.returncode == 1
    t = (REPO / "tally/esp/WsTally/secrets.h.example").read_text()
    assert '#define WIFI_SSID "' in t and '#define WIFI_PASS "' in t


def _code(s):
    """The sketch without // comments, so a commented-out line never counts."""
    return "\n".join(line.split("//", 1)[0] for line in s.splitlines())


def test_one_firmware_for_both_venues_1578():
    # issue 1578: the PP copy dialled tally.lan, the SNV copy atemrpi.local; the lights at the
    # 2.12. / 5.12. events ran yet other builds. One sketch, one host, one parser.
    assert not (REPO / "tally/esp/TallyPP").exists()


def test_the_firmware_logs_on_the_usb_serial_port_1578():
    # Serial1 is GPIO2 (TX only), so nothing reached the USB port of a light on dev1
    s = _code(INO.read_text())
    assert re.search(r"#define USE_SERIAL Serial\b", s) and "Serial1" not in s


def test_the_firmware_keeps_the_wifi_radio_awake_1578():
    s = _code(INO.read_text())
    assert "WiFi.setSleepMode(WIFI_NONE_SLEEP)" in s
    assert "WiFi.setAutoReconnect(true)" in s
    assert "WiFi.persistent(false)" in s


def test_the_loop_prints_nothing_per_iteration_1578():
    # a print on every loop() pass blocks on the UART and starves the WebSocket
    s = _code(INO.read_text())
    loop = s[s.index("void loop()"):]
    assert "SIGNALING" not in loop and 'println("SIGNAL")' not in s


def test_the_firmware_reads_the_plain_frames_and_ignores_the_2me_twins_1578():
    # strih-tally sends `TALLY-PGM n` then its twin `TALLY-PGM2 n`; reading both would shift
    # the stored program into trs twice. The plain form is the one this firmware reads.
    s = _code(INO.read_text())
    assert 'cmd.equals("TALLY-PGM") || cmd.equals("TALLY-PVW")' in s
    assert "TALLY-PGM2" not in s and "TALLY-PGM1" not in s


def test_the_firmware_logs_its_link_state_1578():
    # the reason of a drop must be readable from the light itself: WiFi RSSI + WS state
    s = _code(INO.read_text())
    assert "WiFi.RSSI()" in s
    assert "[WSc] Disconnected" in s and "[WSc] Connected" in s

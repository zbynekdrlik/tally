"""Issue 1587, tally firmware v5 (owner 11.12.2026, verbatim on the ticket: "ked su na wifi tak kazde
tallycko chcem aby na tom matrixe blikalo pismeno a na ake cislo je nastavene cize bude toto blikat A1A1A1
... a ked je pripojene do camboxu tak automaticky ide to tally z camboxu v ktorom je pripojene a vtedy ma
vypnute wifi lebo wifi je nestabilne a nech ho nezatazuje").

- every light carries its own letter (SET-LETTER over USB, stored, in VERSION and JOIN);
- off a cambox a matrix light blinks its letter and its number in the tally colour;
- a light a cambox drives over USB turns its WiFi radio off, and back on when USB goes silent;
- strih-tally relays SET-ID-OF <letter> <n>, so a light on WiFi is re-assigned by its letter.
The letter pictures come from tally_matrix.h compiled on the host; the sketch wiring is read as text
(the Arduino build itself runs in CI, tally/esp/build-firmware.sh)."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
SKETCH = REPO / "tally/esp/WsTally/WsTally.ino"
HEADER = REPO / "tally/esp/WsTally/tally_matrix.h"
sys.path.insert(0, str(REPO / "scripts"))
import strih_tally  # noqa: E402
import strih_tally_decision as decision  # noqa: E402

DRIVER = r'''
#include <stdio.h>
#include "tally_matrix.h"
int main(int argc, char **argv) {
  uint8_t cells[TALLY_MATRIX_N];
  tally_matrix_letter(argv[1][0], cells);
  for (int y = 0; y < TALLY_MATRIX_N; y++) {
    for (int x = 0; x < TALLY_MATRIX_N; x++) putchar((cells[y] >> x) & 1 ? '#' : '.');
    putchar('\n');
  }
  (void)argc;
  return 0;
}
'''


@pytest.fixture(scope="module")
def letter(tmp_path_factory):
    cc = shutil.which("cc")
    assert cc, "no cc on PATH: the matrix header cannot be checked"
    d = tmp_path_factory.mktemp("letter")
    (d / "drv.c").write_text(DRIVER)
    r = subprocess.run([cc, "-std=c99", "-Wall", "-Wextra", "-Werror", "-I", str(HEADER.parent),
                        str(d / "drv.c"), "-o", str(d / "drv")], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return lambda c: subprocess.run([str(d / "drv"), c], capture_output=True, text=True,
                                    check=True).stdout.splitlines()


def _code():
    return SKETCH.read_text()


def _fn(s, sig):
    i = s.index(sig)
    depth, j = 0, s.index("{", i)
    for k in range(j, len(s)):
        depth += {"{": 1, "}": -1}.get(s[k], 0)
        if depth == 0:
            return s[i:k + 1]
    raise AssertionError(sig)


def test_the_letter_a_is_the_5x7_a(letter):
    assert letter("A") == [
        "..###...",
        ".#...#..",
        ".#...#..",
        ".#####..",
        ".#...#..",
        ".#...#..",
        ".#...#..",
        "........",
    ]


def test_every_letter_draws_inside_the_matrix_and_distinctly(letter):
    pics = {c: tuple(letter(c)) for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
    assert len(set(pics.values())) == 26
    for c, pic in pics.items():
        assert len(pic) == 8 and all(len(row) == 8 for row in pic), c
        assert sum(row.count("#") for row in pic) >= 7, c
        assert all(row[0] == "." and row[6:] == ".." for row in pic), c   # x 1..5, like the digit


def test_no_letter_is_the_dash(letter):
    for c in ("-", "a", "1", " "):
        assert letter(c) == ["........"] * 3 + ["..####.."] + ["........"] * 4, c


def test_the_version_is_12_on_both_sides():
    # v6 (owner 11.12.2026): the identity blink only for 10 s; v7: the S3 runs cooler
    # v10: a visible idle dot on the matrix; v11 (issue 1595): the stored WiFi's fingerprint in VERSION
    # v12 (tally#1, tally#2): LINK, roaming, the heat guard
    assert "#define FW_VERSION 16" in _code()
    assert (REPO / "tally/esp/FIRMWARE_VERSION").read_text().strip() == "16"


def test_the_letter_is_stored_after_the_v4_bytes_and_set_over_usb_only():
    s = _code()
    assert "#define EEPROM_SIZE TALLY_NET_EE_END" in s   # tally#9: 170 + 2 WiFi slots
    assert "#define EE_LETTER_MAGIC 168" in s and "#define EE_LETTER 169" in s
    setup = _fn(s, "void setup(")
    assert "loadLetter();" in setup
    usb = _fn(s, "void readUsb(")
    assert 'strncmp(usb_line, "SET-LETTER ", 11) == 0' in usb and "setLetter(usb_line + 11);" in usb
    parse = _fn(s, "void parseMessage( uint8_t * payload ){")
    assert "SET-LETTER" not in parse   # never over WiFi
    setl = _fn(s, "void setLetter(")
    assert "EEPROM.commit();" in setl and "LETTER-SET refused" in setl


def test_version_and_join_carry_the_letter():
    s = _code()
    ver = _fn(s, "void reportVersion(")
    assert "letter=%c" in ver and "light_letter ? light_letter : '-'" in ver
    join = _fn(s, "String joinText(")
    assert 'String(" letter=") + light_letter' in join


def test_the_letter_and_number_blink_only_for_10_s_after_power_on_or_a_new_number():
    """Owner 11.12.2026 (second answer): "ma blikat iba prvych 10sekund po pripojeni do elektriky"."""
    s = _code()
    assert "#define IDENT_SHOW_MS 10000" in s
    ident = _fn(s, "void drawIdentity(")
    assert "tally_matrix_letter(light_letter, cells)" in ident and "tally_matrix_number(tally_id, cells)" in ident
    assert "drawCells(cells, color);" in ident and "IDENT_PHASE_MS" in ident
    blink = _fn(s, "void startBlink(")
    matrix = blink[:blink.index("#else")]
    assert "blink_next = millis() + IDENT_SHOW_MS;" in matrix
    loop = _fn(s, "void loop(")
    b = loop.index("if (blink_steps > 0)")
    n = loop.index("if( !usb_active && (wifi_status == false")
    assert b < n
    ident_calls = [m.start() for m in re.finditer(r"drawIdentity\(", loop)]
    assert len(ident_calls) == 1 and b < ident_calls[0] < n            # only inside the 10 s window
    window = loop[b:n]
    assert "(long)(currentMillis - blink_next) < 0" in window
    assert "tally_color == gray ? white : tally_color" in window        # a camera on air shows red letters
    # the power-on and a new number (USB or by letter) both open the window
    assert "startBlink();" in _fn(s, "void setup(") and "startBlink();" in _fn(s, "void applyId(")


def test_a_cambox_on_usb_turns_the_wifi_off_and_silence_turns_it_back_on():
    s = _code()
    assert "#define WIFI_OFF_AFTER_USB_MS 10000" in s
    radio = _fn(s, "void radioFollowUsb(")
    off = radio.index("WiFi.mode(WIFI_OFF);")
    assert "usb_active && !wifi_off" in radio[:off] and "WIFI_OFF_AFTER_USB_MS" in radio[:off]
    assert "webSocket.disconnect();" in radio[:off]
    on = radio.index("wifiStation();")
    assert "!usb_active && wifi_off" in radio[off:on]
    loop = _fn(s, "void loop(")
    assert "if (usb_active) usb_active_since = currentMillis;" in loop
    assert loop.index("radioFollowUsb(usb_active, currentMillis);") < loop.index("[link]")
    station = _fn(s, "void wifiStation(")
    assert "WiFi.begin(wifi_ssid, wifi_pass)" in station and "WiFi.mode(WIFI_STA);" in station
    assert "wifiStation();" in _fn(s, "void setup(")


def test_set_id_of_reassigns_only_the_named_light_and_never_one_a_cambox_drives():
    s = _code()
    parse = _fn(s, "void parseMessage( uint8_t * payload ){")
    assert 'cmd.equals("SET-ID-OF")' in parse
    of = _fn(s, "void setIdOf(")
    assert "c != light_letter" in of and "usbActive(now)" in of and "applyId(n, false);" in of
    assert of.index("usbActive(now)") < of.index("applyId(n, false);")
    usb_set = _fn(s, "void setId(")
    assert "applyId(n, true);" in usb_set


def test_strih_tally_relays_set_id_of_and_lists_the_letter():
    assert "SET-ID-OF" in strih_tally.RELAY_COMMANDS
    host, fields = decision.parse_join("JOIN ESP-D40592-7 id=7 src=nvs fw=5 board=esp32s3 letter=A")
    assert host == "ESP-D40592-7" and fields["letter"] == "A" and fields["board"] == "esp32s3"
    _, bad = decision.parse_join("JOIN ESP-1 id=7 letter=AB")
    assert "letter" not in bad
    src = (REPO / "scripts/strih_tally.py").read_text()
    assert re.search(r'for k in \("id", "src", "fw", "board", "letter"\)', src)

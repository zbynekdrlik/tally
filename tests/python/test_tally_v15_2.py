"""tally#2 (v15, owner 18.12.2026): the friend's firmware's details taken into ours.

The C3's onboard WS2812 turned off, the heartbeat on the idle dot, the button's white dots + fill +
yellow preview, brightness steps 255/128/48/16 with the idle gray never below 48, the brightness stored
3 s after the last change. The pure parts (tally_button.h) run compiled on the host; the sketch wiring
is read from its source (the CI build compiles it for all three boards).
"""
import re
import subprocess
from pathlib import Path

import pytest

from test_tally_two_boards_firmware_1587 import _code, _fn

HDR = Path(__file__).resolve().parents[2] / "tally/esp/WsTally"
SRC = r"""
#include <stdio.h>
#include <stdlib.h>
#include "tally_button.h"
int main(int argc, char **argv) {
  for (int id = 0; id <= 9; id++) printf("dots %d %u\n", id, (unsigned)tally_id_dots(id, 7));
  printf("dots64 %u\n", (unsigned)tally_id_dots(8, 64));
  for (int l = 0; l <= 255; l += 1) if (tally_gray_luminance(l) != (l < 48 ? 48 : l)) return 1;
  printf("gray %d %d %d\n", tally_gray_luminance(16), tally_gray_luminance(48), tally_gray_luminance(200));
  /* the fill: press at t=1000 (debounced at 1030), sample every 100 ms, release after 1.5 s */
  tally_button b = {0};
  for (uint32_t t = 1000; t < 2600; t++) {
    tally_button_step(&b, 1, t);
    if (t % 100 == 0) printf("fill %u %d\n", t - 1000, tally_button_fill(&b, t, 7));
  }
  return 0;
}
"""


@pytest.fixture(scope="module")
def out(tmp_path_factory):
    d = tmp_path_factory.mktemp("v15")
    (d / "t.c").write_text(SRC)
    for cc, name in (("gcc", "t.c"), ("g++", "t.cpp")):
        if name != "t.c":
            (d / name).write_text(SRC)
        subprocess.run([cc, "-Wall", "-Werror", "-I", str(HDR), "-o", str(d / cc), str(d / name)], check=True)
    res = [subprocess.run([str(d / cc)], check=True, capture_output=True, text=True).stdout for cc in ("gcc", "g++")]
    assert res[0] == res[1]
    return res[0]


def test_the_number_as_dots(out):
    dots = {int(l.split()[1]): int(l.split()[2]) for l in out.splitlines() if l.startswith("dots ")}
    assert dots[0] == 0
    assert [dots[i] for i in range(1, 8)] == [1, 3, 7, 15, 31, 63, 127]
    assert dots[8] == dots[9] == 0b1010101  # 8 = every other LED (0, 2, 4, 6)
    assert "dots64 1431655765" in out        # 0x55555555: never past 32 bits


def test_the_gray_floor(out):
    assert "gray 48 48 200" in out


def test_the_fill_starts_after_200ms_and_reaches_all_at_the_hold(out):
    fill = {int(l.split()[1]): int(l.split()[2]) for l in out.splitlines() if l.startswith("fill ")}
    assert fill[100] == 0 and fill[200] == 0                 # a short press does not flash
    assert 1 <= fill[300] < fill[600] < 7                     # it grows
    assert fill[1000] == 7                                    # full just before the hold fires (1030)
    assert fill[1100] == fill[1500] == 0                      # the hold fired: the number shows instead


def test_the_onboard_led_gets_a_black_frame_before_the_pin_is_held_low():
    s = _code()
    setup = _fn(s, "void setup()")
    black = setup.index("rgbLedWrite(LED_LOW_PIN, 0, 0, 0);")
    assert black < setup.index("pinMode(LED_LOW_PIN, OUTPUT);") < setup.index("pixels.begin();")


def test_the_heartbeat_on_every_pgm_pvw_only_on_the_idle_dot():
    s = _code()
    parse = _fn(s, "void parseMessage(")
    tally = parse[parse.index('cmd.equals("TALLY-PGM") || cmd.equals("TALLY-PVW")'):]
    assert tally.index("hb_until = millis() + HB_MS;") < tally.index("SET-ID-OF")
    assert "#define HB_MS 40" in s
    loop = _fn(s, "void loop()")
    assert "doSignal(hb ? heartbeat : gray, R_DOT, tally_gray_luminance(luminance));" in loop
    # red and green never carry it
    assert loop.count("heartbeat") == 1


def test_the_brightness_is_stored_3s_after_the_last_change():
    s = _code()
    assert s.count("EEPROM.write(EE_LUMI") == 1
    save = _fn(s, "void saveLuminance(")
    assert "EEPROM.write(EE_LUMI, luminance);" in save and "LUMI_SAVE_MS" in save
    assert "#define LUMI_SAVE_MS 3000" in s
    lumi = _fn(s, "void parseMessage(")
    lumi = lumi[lumi.index('"SET-LUMINANCE"'):]
    assert "lumi_dirty = true;" in lumi and "EEPROM.commit" not in lumi
    loop = _fn(s, "void loop()")
    assert loop.index("saveLuminance(currentMillis);") < loop.index("if (updating) return;")


def test_the_floor_is_16_on_the_rings_and_50_on_the_matrix():
    s = _code()
    assert re.search(r"#if LED_MATRIX\s+#define LUMI_MIN 50\s+#else\s+#define LUMI_MIN TALLY_LUMI_MIN", s)
    assert "if (lumi < LUMI_MIN) {" in _fn(s, "uint8_t cappedBrightness(")


def test_the_button_draws_fill_dots_and_yellow():
    s = _code()
    loop = _fn(s, "void loop()")
    fill = loop.index("tally_button_fill(&button, (uint32_t)currentMillis, NUMPIXELS)")
    dots = loop.index("drawDots(white, tally_id_dots(tally_id, NUMPIXELS));")
    yellow = loop.index("doSignal(yellow);")
    assert loop.index("if (updating) return;") < fill < dots < yellow
    assert "lumi_show_until = now + LUMI_SHOW_MS;" in _fn(s, "void readButton(")
    assert "#define LUMI_SHOW_MS 1500" in s and "#define IDENT_DOTS_MS 3000" in s

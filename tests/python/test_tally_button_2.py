"""tally#2 (v14): the ESP32-C3 light's button, tally_button.h compiled on the host."""
import subprocess
from pathlib import Path

import pytest

HDR = Path(__file__).resolve().parents[2] / "tally/esp/WsTally"
SRC = r"""
#include <stdio.h>
#include <stdlib.h>
#include "tally_button.h"
/* argv: start_ms, then pairs <pressed 0/1> <duration ms>; prints "<t> <event>" per event */
int main(int argc, char **argv) {
  tally_button b = {0};
  uint32_t start = (uint32_t)strtoul(argv[1], 0, 10), t = 0;
  for (int i = 2; i + 1 < argc; i += 2)
    for (int n = atoi(argv[i + 1]); n > 0; n--, t++) {
      enum tally_btn_event e = tally_button_step(&b, atoi(argv[i]), start + t);
      if (e) printf("%u %d\n", t, (int)e);
    }
  for (int id = 0; id <= 9; id++) printf("id %d\n", tally_button_next_id(id));
  int l = 255;
  for (int i = 0; i < 4; i++) { l = tally_button_next_luminance(l); printf("lum %d\n", l); }
  return 0;
}
"""
SHOW, NEXT, BRIGHT = 1, 2, 3


@pytest.fixture(scope="module")
def prog(tmp_path_factory):
    d = tmp_path_factory.mktemp("button")
    (d / "t.c").write_text(SRC)
    subprocess.run(["gcc", "-Wall", "-Werror", "-I", str(HDR), "-o", str(d / "t"), str(d / "t.c")], check=True)
    return str(d / "t")


def run(prog, *steps, start=1000):
    out = subprocess.run([prog, str(start), *map(str, steps)], check=True, capture_output=True, text=True).stdout
    return [int(l.split()[1]) for l in out.splitlines() if l[0].isdigit()], out


def test_a_short_press_is_brightness(prog):
    assert run(prog, 0, 100, 1, 200, 0, 200)[0] == [BRIGHT]


def test_a_bounce_is_no_press(prog):
    assert run(prog, 0, 100, 1, 10, 0, 200)[0] == []


def test_hold_shows_the_number_then_short_presses_step_it(prog):
    assert run(prog, 1, 1500, 0, 300, 1, 200, 0, 300, 1, 200, 0, 300)[0] == [SHOW, NEXT, NEXT]


def test_each_press_keeps_the_window_open_and_it_closes(prog):
    ev = run(prog, 1, 1500, 0, 5000, 1, 200, 0, 5000, 1, 200, 0, 6500, 1, 200, 0, 200)[0]
    assert ev == [SHOW, NEXT, NEXT, BRIGHT]


def test_a_long_hold_fires_once_and_still_opens_the_window(prog):
    assert run(prog, 1, 9000, 0, 100, 1, 200, 0, 100)[0] == [SHOW, NEXT]


def test_the_clock_wrap(prog):
    assert run(prog, 1, 1500, 0, 300, 1, 200, 0, 300, start=2**32 - 800)[0] == [SHOW, NEXT]


def test_number_and_brightness_cycles(prog):
    out = run(prog)[1].split()
    assert out[1:20:2] == ["1", "2", "3", "4", "5", "6", "7", "8", "1", "1"]
    assert out[21:28:2] == ["130", "50", "255", "130"]

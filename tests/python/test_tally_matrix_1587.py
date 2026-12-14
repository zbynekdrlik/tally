"""issue 1587: what the ESP32-S3 8x8 matrix tally light draws. tally/esp/WsTally/tally_matrix.h is pure
C; this compiles it on the host (as C and as C++, the way the Arduino build reads it) with a small
driver and reads the pictures and the pixel indexes back."""
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
HEADER = REPO / "tally/esp/WsTally/tally_matrix.h"

DRIVER = r'''
#include <stdio.h>
#include <stdlib.h>
#include "tally_matrix.h"
int main(int argc, char **argv) {
  if (argv[1][0] == 'n') {                 /* n <id>: the number picture, '#' = lit */
    uint8_t cells[TALLY_MATRIX_N];
    tally_matrix_number(atoi(argv[2]), cells);
    for (int y = 0; y < TALLY_MATRIX_N; y++) {
      for (int x = 0; x < TALLY_MATRIX_N; x++) putchar((cells[y] >> x) & 1 ? '#' : '.');
      putchar('\n');
    }
  } else if (argv[1][0] == 'i') {          /* i <rotation>: the index of every cell, row by row */
    for (int y = 0; y < TALLY_MATRIX_N; y++)
      for (int x = 0; x < TALLY_MATRIX_N; x++) printf("%d\n", tally_matrix_index(x, y, atoi(argv[2])));
  } else {                                 /* c: the centre pixels */
    for (int i = 0; i < 64; i++) if (tally_matrix_is_centre(i)) printf("%d\n", i);
  }
  (void)argc;
  return 0;
}
'''


@pytest.fixture(scope="module", params=["cc", "c++"])
def prog(request, tmp_path_factory):
    """The driver built from the header. A missing compiler FAILS (CI's ubuntu runner has both)."""
    compiler = shutil.which(request.param)
    assert compiler, f"no {request.param} on PATH: the matrix header cannot be checked"
    d = tmp_path_factory.mktemp(request.param.replace("+", "p"))
    src = d / ("drv.c" if request.param == "cc" else "drv.cpp")
    src.write_text(DRIVER)
    exe = d / "drv"
    std = ["-std=c99"] if request.param == "cc" else ["-std=c++17"]
    r = subprocess.run([compiler, *std, "-Wall", "-Wextra", "-Werror", "-I", str(HEADER.parent), str(src),
                        "-o", str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

    def run(*args):
        return subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, check=True).stdout
    return run


def picture(run, n):
    return run("n", n).splitlines()


def test_one_digit_is_the_big_5x7_glyph(prog):
    assert picture(prog, 7) == [
        ".#####..",
        ".....#..",
        "....#...",
        "...#....",
        "..#.....",
        "..#.....",
        "..#.....",
        "........",
    ]
    assert picture(prog, 1) == [
        "...#....",
        "..##....",
        "...#....",
        "...#....",
        "...#....",
        "...#....",
        "..###...",
        "........",
    ]


def test_two_digits_are_two_3x5_glyphs(prog):
    assert picture(prog, 12) == [
        "........",
        ".#..###.",
        "##....#.",
        ".#..###.",
        ".#..#...",
        "###.###.",
        "........",
        "........",
    ]


def test_no_number_is_a_dash(prog):
    dash = ["........"] * 3 + ["..####.."] + ["........"] * 4
    for n in (0, 100, -3):
        assert picture(prog, n) == dash, n


def test_every_camera_number_draws_inside_the_matrix_and_distinctly(prog):
    seen = {}
    for n in range(1, 100):
        pic = "\n".join(picture(prog, n))
        assert pic.count("#") >= 3, n
        assert pic not in seen, (n, seen.get(pic))
        seen[pic] = n


def test_rotation_0_is_the_progressive_row_wiring(prog):
    """Waveshare ESP32-S3-Matrix demos: index = row * 8 + col."""
    assert [int(x) for x in prog("i", 0).split()] == list(range(64))


def test_each_rotation_is_a_quarter_turn_and_a_permutation(prog):
    idx = {r: [int(x) for x in prog("i", r).split()] for r in range(4)}
    for r in range(4):
        assert sorted(idx[r]) == list(range(64)), r
    # picture top-left (0,0) lands on the wiring's corners turning clockwise
    assert [idx[r][0] for r in range(4)] == [0, 7, 63, 56]
    # turning twice by 1 = turning by 2: cell (x,y) -> rot1 -> rot1 again
    rot1 = idx[1]
    def cell_of(i):
        return i % 8, i // 8
    twice = [rot1[(lambda c: c[1] * 8 + c[0])(cell_of(rot1[k]))] for k in range(64)]
    assert twice == idx[2]


def test_the_centre_is_the_middle_2x2_in_every_rotation(prog):
    assert [int(x) for x in prog("c").split()] == [27, 28, 35, 36]
    for r in range(4):
        idx = [int(x) for x in prog("i", r).split()]
        middle = {idx[y * 8 + x] for y in (3, 4) for x in (3, 4)}
        assert middle == {27, 28, 35, 36}, r

"""Issue 1587 (owner 11.12.2026: "a strasne je horuce to tallycko to silu mas dobre?"): the ESP32-S3 matrix
light ran hot -- the whole matrix red at the 40/255 cap (~200 mA in the LEDs), the CPU at 240 MHz in a
loop that never yields, and the WiFi radio always awake. v7: a lower LED cap, the CPU at 80 MHz (WiFi
runs there), a 2 ms yield per loop pass on the S3, and the chip temperature on the 10 s link line so a
fix is measured, never guessed. The ESP8266 ring is unchanged."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SKETCH = REPO / "tally/esp/WsTally/WsTally.ino"


def _code():
    return "\n".join(line.split("//", 1)[0] for line in SKETCH.read_text().splitlines())


def _fn(s, sig):
    start = s.index(sig)
    while s.index(";", start) < s.index("{", start):
        start = s.index(sig, start + 1)
    depth = 0
    for i in range(s.index("{", start), len(s)):
        depth += {"{": 1, "}": -1}.get(s[i], 0)
        if depth == 0:
            return s[start:i + 1]
    raise AssertionError(sig)


def _s3_block(s):
    i = s.index('#define BOARD_NAME "esp32s3"')
    return s[i:s.index("#endif", i)]


def test_the_s3_led_cap_is_lower():
    cap = int(re.search(r"#define BRIGHTNESS_CAP (\d+)", _s3_block(_code())).group(1))
    assert cap <= 24, cap   # full red on 64 LEDs <= 64 x 20 mA x 24/255 = 120 mA


def test_the_s3_cpu_runs_at_80_mhz():
    setup = _fn(_code(), "void setup(")
    i = setup.index("setCpuFrequencyMhz(80);")
    assert "#if !defined(ESP8266)" in setup[:i]
    assert i < setup.index("wifiStation();")   # before the radio starts


def test_the_s3_loop_yields_every_pass():
    loop = _fn(_code(), "void loop(")
    head = loop[:loop.index("readUsb(currentMillis);")]
    assert "#if !defined(ESP8266)" in head and "delay(2);" in head


def test_the_link_line_carries_the_chip_temperature_on_the_s3():
    loop = _fn(_code(), "void loop(")
    link = loop[loop.index("[link]") - 300:loop.index("[link]") + 600]
    assert "temperatureRead()" in link and "temp=" in link


def test_the_version_is_7():
    s = SKETCH.read_text()
    assert "#define FW_VERSION 7" in s
    assert (REPO / "tally/esp/FIRMWARE_VERSION").read_text().strip() == "7"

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


def test_the_s3_cpu_is_never_slowed_below_240_mhz():
    """v8 (board B, 11.12.2026): at 80 MHz with the WiFi on, the 64-pixel stream (refilled by interrupt)
    came out corrupted -- scrambled glyphs at full brightness -- while a 240 MHz probe on the same board
    drew the expected pixels (owner's read: "1"). The heat is cut by the LED cap, the yielding loop and
    the radio off on a cambox, never by the CPU clock."""
    assert "setCpuFrequencyMhz(" not in _code()


def test_the_s3_loop_yields_every_pass():
    loop = _fn(_code(), "void loop(")
    head = loop[:loop.index("readUsb(currentMillis);")]
    assert "#if !defined(ESP8266)" in head and "delay(2);" in head


def test_the_link_line_carries_the_chip_temperature_on_the_s3():
    loop = _fn(_code(), "void loop(")
    link = loop[loop.index("[link]") - 300:loop.index("[link]") + 600]
    assert "temperatureRead()" in link and "temp=" in link


def test_the_version_is_12():
    """v12 (tally#1, tally#2): the heat guard + LINK + roaming came after the v7 heat work."""
    s = SKETCH.read_text()
    assert "#define FW_VERSION 15" in s
    assert (REPO / "tally/esp/FIRMWARE_VERSION").read_text().strip() == "15"


def test_a_reset_from_the_usb_host_restarts_once_so_the_leds_start_clean():
    """v9 (owner 11.12.2026: "preco po tvojom nahrati nezacne tallycko bezat ale musim ho odpojit
    pripojit"): esptool's reset after a flash (and a cambox update) is a reset from the USB peripheral,
    not a power-on: the program ran (it answered VERSION) but the matrix stayed frozen until a power
    cycle. The first thing setup does on such a reset is one software restart, which resets the
    peripherals; the boot line names the reset reason."""
    setup = _fn(_code(), "void setup(")
    i = setup.index("esp_reset_reason()")
    assert "#if !defined(ESP8266)" in setup[:i]
    assert i < setup.index("pixels.begin();")            # before any LED is touched
    head = setup[i:i + 300]
    assert "ESP_RST_USB" in head and "ESP_RST_JTAG" in head and "esp_restart();" in head
    assert "reset=%d" in _code()                         # the boot line names it


def test_the_matrix_idle_dot_is_visible():
    """v10: the idle dot (camera neither on program nor on preview) was the ring's (100, 80, 60) under the
    matrix's 24/255 cap, about 4 % -- so dim the owner read a running light as "not started". The matrix
    draws it from a light colour that survives the cap; the ring keeps its own."""
    s = _code()
    m = re.search(r"#if LED_MATRIX\s*\n\s*uint32_t gray = pixels\.Color\((\d+), (\d+), (\d+)\);", s)
    assert m, "the matrix has its own idle colour"
    assert min(int(v) for v in m.groups()) >= 150
    assert "uint32_t gray = pixels.Color(100, 80, 60);" in s   # the ring's, unchanged

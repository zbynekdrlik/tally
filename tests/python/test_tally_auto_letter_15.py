"""tally#15: a new light gets its letter by itself. The cambox reports its S3 light's letter to strih-tally,
which knows the letters taken and answers a light without one with the first free letter."""
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

from websockets.asyncio.client import connect

SCRIPTS = Path(__file__).resolve().parent.parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import strih_tally as st  # noqa: E402
import strih_tally_decision as d  # noqa: E402

spec = importlib.util.spec_from_file_location("cambox_tally_letters", SCRIPTS / "cambox_tally.py")
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)

S3 = "VERSION 18 wifi=set wififp=- nets=1 id=2 src=usb ota=set board=esp32s3 letter=%s"


def test_the_report_is_read_strictly():
    assert d.parse_light_letter("LIGHT-LETTER 412604 G") == ("412604", "G")
    assert d.parse_light_letter("LIGHT-LETTER 40877C -") == ("40877C", None)
    for bad in ("LIGHT-LETTER 412604", "LIGHT-LETTER 41260 G", "LIGHT-LETTER 412604 g", "LIGHT-LETTER 412604 GG", ""):
        assert d.parse_light_letter(bad) is None, bad


def test_the_first_free_letter_or_the_lights_own():
    letters = {"A": "411838", "E": "40877C"}
    assert d.letter_for(letters, {"B", "C", "D"}, "412604") == "F"      # B-D: known only from the owner's table
    assert d.letter_for(letters, {"B"}, "40877C") == "E"                # wiped: its own one again
    assert d.letter_for({}, set("ABCDEFGHIJKLMNOPQRSTUVWXYZ"), "412604") is None


# --- the cambox half (Keeper) ---


def _keeper(letter, board="esp32s3"):
    k = ct.Keeper(2, 18, {})
    k.reset(0.0, "esp32s3", "412604")
    k.on_version(ct.parse_version((S3 % letter).replace("esp32s3", board)))
    return k


def test_a_light_is_reported_once_and_again_after_the_relay_came_back():
    k = _keeper("G")
    assert k.letter_report(1.0) == "LIGHT-LETTER 412604 G"
    assert k.letter_report(500.0) is None
    k.relay_lost()
    assert k.letter_report(501.0) == "LIGHT-LETTER 412604 G"


def test_a_light_without_a_letter_asks_until_it_has_one():
    k = _keeper("-")
    assert k.letter_report(1.0) == "LIGHT-LETTER 412604 -"
    assert k.letter_report(2.0) is None
    assert k.letter_report(1.0 + ct.LETTER_ASK_EVERY_S) == "LIGHT-LETTER 412604 -"
    k.on_relay("SET-LETTER 40877C E")                                   # meant for the light unplugged before
    assert b"SET-LETTER" not in b"".join(k.lines(40.0))
    k.on_relay("SET-LETTER 412604 H")
    assert k.lines(41.0) == [b"SET-LETTER H\n"]
    k.on_version(ct.parse_version(S3 % "H"))
    assert k.letter_report(42.0) == "LIGHT-LETTER 412604 H"
    k.on_relay("SET-LETTER 412604 J")                                   # a lettered light keeps its letter
    assert b"SET-LETTER" not in b"".join(k.lines(60.0))


def test_who_is_never_reported():
    assert _keeper("-", "esp32c3").letter_report(1.0) is None           # a ring cannot show a letter
    assert _keeper("-", "esp8266").letter_report(1.0) is None
    k = ct.Keeper(2, 18, {})
    k.reset(0.0, "esp32s3")                                             # no MAC in its USB name
    k.on_version(ct.parse_version(S3 % "-"))
    assert k.letter_report(1.0) is None
    k = _keeper("-")
    k.flash_done("d", True, 1.0)                                        # just flashed: its own letter comes first
    k.on_version(ct.parse_version(S3 % "-"))
    k.carry_letter = "A"
    assert k.letter_report(2.0) is None


def test_the_mac_comes_from_the_usb_serial(tmp_path):
    dev = tmp_path / "devices" / "usb2" / "2-3"
    (dev / "2-3:1.0").mkdir(parents=True)
    (dev / "idVendor").write_text("303a\n")
    tty = tmp_path / "class" / "tty" / "ttyACM0"
    tty.mkdir(parents=True)
    (tty / "device").symlink_to(dev / "2-3:1.0")
    assert ct.light_mac("/dev/ttyACM0", str(tmp_path)) is None
    (dev / "serial").write_text("D4:05:92:41:26:04\n")
    assert ct.light_mac("/dev/ttyACM0", str(tmp_path)) == "412604"
    (dev / "serial").write_text("0001\n")
    assert ct.light_mac("/dev/ttyACM0", str(tmp_path)) is None


# --- the relay half ---


def _relay(tmp_path, body):
    async def go():
        tally = st.Tally("ws://127.0.0.1:1", wanted_path=str(tmp_path / "wanted.json"))
        await tally.start_server("127.0.0.1", 0)
        try:
            await body(tally, "ws://127.0.0.1:%d" % tally._listen[1])
        finally:
            await tally.close()
    asyncio.run(go())


async def _ask(ws, text, word="SET-LETTER"):
    await ws.send(text)
    async with asyncio.timeout(5):
        while True:
            got = await ws.recv()
            if got.startswith(word):
                return got


def test_the_relay_gives_free_letters_and_keeps_them(tmp_path):
    (tmp_path / "wanted.json").write_text('{"A": 7, "B": 3, "C": 4, "D": 5}')

    async def first(tally, url):
        async with connect(url) as cam2, connect(url) as wifi:
            await cam2.send("JOIN CAM2-usb")
            await wifi.send("JOIN ESP-40877C-2 id=2 src=nvs fw=18 board=esp32s3 letter=E")
            async with asyncio.timeout(5):
                while "E" not in tally.letters:                         # learned from a WiFi light's JOIN
                    await asyncio.sleep(0.01)
            assert await _ask(cam2, "LIGHT-LETTER 412604 -") == "SET-LETTER 412604 F"
            assert await _ask(cam2, "LIGHT-LETTER 4124B4 -") == "SET-LETTER 4124B4 G"
            assert await _ask(cam2, "LIGHT-LETTER 412604 -") == "SET-LETTER 412604 F"   # asked again: the same
    _relay(tmp_path, first)
    assert json.loads((tmp_path / "letters.json").read_text()) == {"E": "40877C", "F": "412604", "G": "4124B4"}

    async def after_a_restart(tally, url):
        async with connect(url) as cam5:
            await cam5.send("JOIN CAM5-usb")
            assert await _ask(cam5, "LIGHT-LETTER 40877C -") == "SET-LETTER 40877C E"
            assert await _ask(cam5, "LIGHT-LETTER 414141 -") == "SET-LETTER 414141 H"
    _relay(tmp_path, after_a_restart)


def test_two_lights_with_one_letter_are_said(tmp_path, caplog):
    caplog.set_level("INFO")

    async def body(tally, url):
        async with connect(url) as cam2:
            await cam2.send("JOIN CAM2-usb")
            await cam2.send("LIGHT-LETTER 412604 G")
            await cam2.send("LIGHT-LETTER 40877C G")
            assert await _ask(cam2, "LIGHT-LETTER 414141 -") == "SET-LETTER 414141 A"
            assert tally.letters["G"] == "412604"
    _relay(tmp_path, body)
    assert "letter G is on two lights" in caplog.text


def test_only_a_cambox_is_answered_and_nobody_else_hears_it(tmp_path):
    async def body(tally, url):
        async with connect(url) as cam2, connect(url) as wifi, connect(url) as stranger:
            await cam2.send("JOIN CAM2-usb")
            await wifi.send("JOIN ESP-411838-7 id=7 src=nvs fw=18 board=esp32s3 letter=A")
            await stranger.send("LIGHT-LETTER 999999 -")
            assert await _ask(cam2, "LIGHT-LETTER 412604 -") == "SET-LETTER 412604 B"
            await cam2.send("SET-LUMINANCE 5")
            async with asyncio.timeout(5):
                heard = []
                while not heard or not heard[-1].startswith("SET-LUMINANCE"):
                    heard.append(await wifi.recv())
            assert not [t for t in heard if "LETTER" in t]
            assert "999999" not in tally.letters.values()
    _relay(tmp_path, body)


def test_a_broken_letters_file_is_set_aside(tmp_path):
    p = tmp_path / "letters.json"
    p.write_text('{"A": "411838", "b": "412604", "C": 7, "D": "xyz"}')
    assert st.load_letters(str(p)) == {"A": "411838"}
    p.write_text("{")
    assert st.load_letters(str(p)) == {} and (tmp_path / "letters.json.bad").exists()

"""issue 1587 (dcontroller#246 ask, comment 7638059369): /api/status names the last-seen driver of every
letter, not only of a connected light. dcontroller's table offers "Change" only for a WiFi light; a
cambox light that is off was just a `wanted` letter, indistinguishable from a WiFi one. strih-tally
keeps each letter's last JOIN source (usb = cambox, else wifi) in its StateDirectory, like the wishes."""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally  # noqa: E402
import strih_tally_decision as d  # noqa: E402


def test_the_status_carries_the_drivers():
    st = d.status_json(app="strih-tally", version="v", run_id="r", obs_connected=True, pgm=3, pvw=5,
                       program_scene="Cam 3", preview_scene="Cam 5", lamps=[], now=1000.0,
                       wanted={"A": 7}, drivers={"B": "wifi", "A": "cambox"})
    assert st["drivers"] == {"A": "cambox", "B": "wifi"}
    assert list(st["drivers"]) == ["A", "B"]


def test_no_drivers_is_an_empty_table():
    st = d.status_json(app="strih-tally", version="v", run_id="r", obs_connected=True, pgm=3, pvw=5,
                       program_scene="Cam 3", preview_scene="Cam 5", lamps=[], now=1000.0)
    assert st["drivers"] == {}


def test_a_join_records_its_letters_driver_and_it_survives_a_restart(tmp_path):
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
    from test_strih_tally_service_1417 import FakeObs

    wanted = tmp_path / "wanted.json"

    async def go():
        obs = await serve(FakeObs().handler, "127.0.0.1", 0)
        url = "ws://127.0.0.1:%d" % obs.sockets[0].getsockname()[1]
        t = strih_tally.Tally(url, retry_s=0.1, wanted_path=str(wanted))
        srv = await t.start_server("127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}/") as a, connect(f"ws://127.0.0.1:{port}/") as b:
            await a.send("JOIN ESP-411838-7 id=7 src=usb fw=10 board=esp32s3 letter=A")
            await b.send("JOIN ESP-412110-3 id=3 src=nvs fw=10 board=esp32s3 letter=B")
            await asyncio.sleep(0.3)
            assert t.drivers == {"A": "cambox", "B": "wifi"}
            assert t.status_json()["drivers"] == {"A": "cambox", "B": "wifi"}
        # A unplugged from its cambox comes back on WiFi: its last-seen driver follows
        async with connect(f"ws://127.0.0.1:{port}/") as a:
            await a.send("JOIN ESP-411838-7 id=7 src=nvs fw=10 board=esp32s3 letter=A")
            await asyncio.sleep(0.3)
        await t.stop(); srv.close(); obs.close()
    asyncio.run(go())
    assert json.loads((tmp_path / "drivers.json").read_text()) == {"A": "wifi", "B": "wifi"}
    assert strih_tally.Tally("ws://127.0.0.1:9", wanted_path=str(wanted)).drivers == {"A": "wifi", "B": "wifi"}


def test_a_join_without_a_letter_or_source_records_nothing(tmp_path):
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve
    from test_strih_tally_service_1417 import FakeObs

    async def go():
        obs = await serve(FakeObs().handler, "127.0.0.1", 0)
        url = "ws://127.0.0.1:%d" % obs.sockets[0].getsockname()[1]
        t = strih_tally.Tally(url, retry_s=0.1, wanted_path=str(tmp_path / "wanted.json"))
        srv = await t.start_server("127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}/") as a:
            await a.send("JOIN ESP-61B812-1 id=1 src=dip fw=3")      # an ESP8266: no letter
            await a.send("JOIN ESP-412238-0 fw=10 letter=C")          # no source
            await asyncio.sleep(0.3)
        assert t.drivers == {}
        await t.stop(); srv.close(); obs.close()
    asyncio.run(go())
    assert not (tmp_path / "drivers.json").exists()


def test_a_broken_drivers_file_is_skipped(tmp_path):
    (tmp_path / "drivers.json").write_text('{"A": "cambox", "b": "wifi", "C": "radio", "D": "wifi"}')
    t = strih_tally.Tally("ws://127.0.0.1:9", wanted_path=str(tmp_path / "wanted.json"))
    assert t.drivers == {"A": "cambox", "D": "wifi"}
    (tmp_path / "drivers.json").write_text('{"A": ')
    assert strih_tally.Tally("ws://127.0.0.1:9", wanted_path=str(tmp_path / "wanted.json")).drivers == {}

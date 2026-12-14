"""issue 1587: the numbers the owner gave per letter survive a strih-tally restart (a deploy, a reboot).
A light only takes its number when it next joins on WiFi, so a wish kept in memory alone was lost by a
restart before that light came on. The unit keeps it in its StateDirectory."""
import asyncio
import json
import logging
import os
import pathlib
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]


def test_a_wish_is_written_and_read_back(tmp_path):
    from websockets.asyncio.client import connect
    from test_strih_tally_service_1417 import FakeObs
    from websockets.asyncio.server import serve

    path = tmp_path / "wanted.json"

    async def go():
        fake = FakeObs()
        obs = await serve(fake.handler, "127.0.0.1", 0)
        url = "ws://127.0.0.1:%d" % obs.sockets[0].getsockname()[1]
        t = strih_tally.Tally(url, retry_s=0.1, wanted_path=str(path))
        srv = await t.start_server("127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        async with connect(f"ws://127.0.0.1:{port}/") as s:
            await s.send("SET-ID-OF B 3")
            await s.send("SET-ID-OF C 4")
            await s.send("SET-ID-OF B 6")
            await asyncio.sleep(0.3)
        await t.stop(); srv.close(); obs.close()
    asyncio.run(go())
    assert json.loads(path.read_text()) == {"B": 6, "C": 4}
    assert strih_tally.Tally("ws://127.0.0.1:9", wanted_path=str(path)).wanted == {"B": 6, "C": 4}


def test_no_file_yet_is_no_wishes(tmp_path):
    assert strih_tally.Tally("ws://127.0.0.1:9", wanted_path=str(tmp_path / "wanted.json")).wanted == {}


def test_a_broken_file_is_logged_and_never_stops_the_service(tmp_path, caplog):
    path = tmp_path / "wanted.json"
    path.write_text('{"B": 3, "c": 4, "D": 0, "E": "x"')   # cut short
    caplog.set_level(logging.WARNING, logger="strih-tally")
    assert strih_tally.Tally("ws://127.0.0.1:9", wanted_path=str(path)).wanted == {}
    assert "wanted.json" in caplog.text
    path.write_text('{"B": 3, "c": 4, "D": 0, "E": "x", "F": 99}')   # only valid letters and numbers
    assert strih_tally.Tally("ws://127.0.0.1:9", wanted_path=str(path)).wanted == {"B": 3, "F": 99}


def test_the_unit_keeps_a_state_directory_and_the_service_uses_it():
    unit = (REPO / "systemd" / "strih-tally.service.in").read_text()
    assert "\nStateDirectory=strih-tally\n" in unit
    src = (REPO / "scripts" / "strih_tally.py").read_text()
    assert 'os.environ.get("STATE_DIRECTORY")' in src

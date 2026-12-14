"""issue 1587 (owner 11.12.2026, "a-7 B-3 c-4 d-5"): a re-assign by letter must reach a light that is
OFF when it is sent. strih-tally remembers the last `SET-ID-OF <letter> <n>` per letter and sends it to
a WiFi light with that letter when it JOINs with another number; a cambox's light (src=usb) keeps the
cambox's number, a light already on the number gets nothing."""
import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally_decision as d  # noqa: E402


@pytest.mark.parametrize("text, want", [
    ("SET-ID-OF B 3", ("B", 3)),
    ("SET-ID-OF Z 99", ("Z", 99)),
    ("SET-ID-OF b 3", None),
    ("SET-ID-OF B 0", None),
    ("SET-ID-OF B 100", None),
    ("SET-ID-OF BB 3", None),
    ("SET-ID-OF B", None),
    ("SET-ID-OF B 3 4", None),
    ("TALLY-PGM 3", None),
])
def test_parse_set_id_of(text, want):
    assert d.parse_set_id_of(text) == want


@pytest.mark.parametrize("fields, want", [
    ({"id": 0, "src": "none", "letter": "B"}, "SET-ID-OF B 3"),
    ({"id": 6, "src": "nvs", "letter": "B"}, "SET-ID-OF B 3"),
    ({"id": 3, "src": "nvs", "letter": "B"}, None),     # already on it
    ({"id": 4, "src": "usb", "letter": "B"}, None),     # a cambox drives it
    ({"id": 0, "src": "none", "letter": "C"}, None),    # no wish for C
    ({"id": 0, "src": "none"}, None),                   # no letter (before v5, an ESP8266)
])
def test_wanted_text(fields, want):
    assert d.wanted_text({"B": 3}, fields) == want


def test_a_light_that_joins_later_gets_its_number():
    from websockets.asyncio.client import connect
    from test_strih_tally_service_1417 import FakeObs, start

    async def drain(ws):
        texts = []
        while True:
            try:
                texts.append(await asyncio.wait_for(ws.recv(), 0.5))
            except asyncio.TimeoutError:
                return texts

    async def go():
        obs, t, srv, port = await start(FakeObs())
        async with connect(f"ws://127.0.0.1:{port}/") as sender:
            await sender.send("SET-ID-OF B 3")
            await asyncio.sleep(0.3)
        assert t.wanted == {"B": 3}
        assert t.state_json()["wanted"] == {"B": 3}
        async with connect(f"ws://127.0.0.1:{port}/") as b, connect(f"ws://127.0.0.1:{port}/") as c:
            await b.send("JOIN ESP-412110-0 id=0 src=none fw=10 board=esp32s3 letter=B")
            await c.send("JOIN ESP-412238-4 id=4 src=nvs fw=10 board=esp32s3 letter=C")
            await asyncio.sleep(0.3)
            got_b, got_c = await drain(b), await drain(c)
            assert "SET-ID-OF B 3" in got_b
            assert not any(x.startswith("SET-ID-OF") for x in got_c)
            await b.send("JOIN ESP-412110-3 id=3 src=nvs fw=10 board=esp32s3 letter=B")  # it took it
            await asyncio.sleep(0.3)
            assert not any(x.startswith("SET-ID-OF") for x in await drain(b))
        await t.stop(); srv.close(); obs.close()
    asyncio.run(go())


def test_a_cambox_light_is_never_sent_a_wish():
    from websockets.asyncio.client import connect
    from test_strih_tally_service_1417 import FakeObs, start

    async def go():
        obs, t, srv, port = await start(FakeObs())
        async with connect(f"ws://127.0.0.1:{port}/") as sender:
            await sender.send("SET-ID-OF A 2")
            await asyncio.sleep(0.3)
        async with connect(f"ws://127.0.0.1:{port}/") as a:
            await a.send("JOIN ESP-411838-7 id=7 src=usb fw=10 board=esp32s3 letter=A")
            await asyncio.sleep(0.3)
            texts = []
            while True:
                try:
                    texts.append(await asyncio.wait_for(a.recv(), 0.5))
                except asyncio.TimeoutError:
                    break
            assert not any(x.startswith("SET-ID-OF") for x in texts)
        await t.stop(); srv.close(); obs.close()
    asyncio.run(go())

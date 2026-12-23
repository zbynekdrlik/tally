"""tally#14: strih-tally follows vswitcher (API v1, zbynekdrlik/vswitcher docs/API.md), which replaces OBS on
the strih. The rule is pure (strih_tally_decision.vswitcher_state); the loop runs here against a small server
that speaks the API's messages, with real light clients on the relay."""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "scripts"))
import strih_tally as st  # noqa: E402
import strih_tally_decision as d  # noqa: E402


def vs(program, preview, seen, ready, active=False, moderatori="cam3", rev=1, **more):
    return {"api": 1, "rev": rev, "program": program, "preview": preview,
            "transition": {"active": active, "kind": "fade", "durationMs": 500},
            "tally": {"program": seen, "preview": ready}, "moderatori": {"camera": moderatori},
            "sources": [{"id": f"cam{n}", "name": f"Cam {n}", "kind": "camera", "signal": "ok"} for n in range(1, 8)]
            + [{"id": "moderatori", "name": "Moderatori", "kind": "composition", "signal": "ok"},
               {"id": "bible", "name": "Bible", "kind": "page", "signal": "ok"}], **more}


@pytest.mark.parametrize("state,want", [
    (vs("cam1", "cam2", ["cam1"], ["cam2"]), (1, 2)),
    (vs("bible", "cam2", [], ["cam2"]), (0, 2)),                                  # a page on air: no camera
    (vs("moderatori", "cam1", ["cam3"], ["cam1"]), (3, 1)),                       # the camera in Moderatori
    (vs("cam5", "cam2", ["cam5", "cam2"], ["cam2"], active=True), (5, 2)),        # a fade: its target
    (vs("cam5", "cam2", ["cam2", "cam5"], ["cam2"], active=True), (5, 2)),        # the order says nothing
    (vs("moderatori", "cam2", ["cam2", "cam3"], ["cam2"], active=True), (3, 2)),
    (vs("bible", "cam2", ["cam2"], ["cam2"], active=True), (2, 2)),               # still seen while it fades out
    (vs("bible", "cam2", ["cam2", "cam4"], [], active=True), (0, 0)),             # several, none the target
    (vs("cam12", None, ["cam12", "camera-info", "cam0", "camx"], []), (12, 0)),   # only camera ids count
])
def test_which_camera_is_lit(state, want):
    assert d.vswitcher_state(state) == want


class FakeVswitcher:
    """The server's side of /api/v1/ws: the whole state first, then what the test sends."""

    def __init__(self, state):
        self.state, self.conns, self.got, self.alive = state, [], [], True

    async def handler(self, ws):
        self.conns.append(ws)
        await ws.send(json.dumps({"type": "state", "state": self.state}))

        async def beat():
            while True:
                await asyncio.sleep(0.05)
                if self.alive:
                    await ws.send(json.dumps({"type": "alive", "rev": self.state["rev"]}))
        task = asyncio.create_task(beat())
        try:
            async for raw in ws:
                msg = json.loads(raw)
                self.got.append(msg)
                if msg["type"] == "state":
                    await ws.send(json.dumps({"type": "state", "state": self.state}))
        finally:
            task.cancel()

    async def change(self, skip=0, **parts):
        self.state = {**self.state, **parts, "rev": self.state["rev"] + 1 + skip}
        await self.conns[-1].send(json.dumps({"type": "change", "rev": self.state["rev"], "set": parts}))


class Light:
    """A light on the relay; it keeps the plain TALLY frames."""

    def __init__(self, ws):
        self.ws, self.texts = ws, []

    async def until(self, *want, seconds=5):
        """Read until the last frames are `want`."""
        async with asyncio.timeout(seconds):
            while tuple(self.texts[-len(want):]) != want:
                text = await self.ws.recv()
                if text.split()[0] in ("TALLY-PGM", "TALLY-PVW", "TALLY-TRS"):
                    self.texts.append(text)


def scenario(state, body, **kw):
    async def go():
        fake = FakeVswitcher(state)
        async with serve(fake.handler, "127.0.0.1", 0) as srv:
            url = "ws://127.0.0.1:%d/api/v1/ws" % srv.sockets[0].getsockname()[1]
            tally = st.Tally("ws://127.0.0.1:1", vswitcher_url=url, resend_s=60, retry_s=0.05, **kw)
            await tally.start_server("127.0.0.1", 0)
            try:
                async with asyncio.timeout(5):
                    while not tally.obs_connected:
                        await asyncio.sleep(0.01)
                async with connect("ws://127.0.0.1:%d" % tally._listen[1]) as ws:
                    await ws.send("JOIN ESP-1-2 id=2 src=nvs fw=18 board=esp32s3 letter=E")
                    await body(fake, tally, Light(ws))
            finally:
                await tally.close()
    asyncio.run(go())


def test_the_lamps_follow_a_cut_and_a_fade():
    async def body(fake, tally, light):
        await light.until("TALLY-PVW 2", "TALLY-PGM 1")
        await fake.change(program="cam2", preview="cam1", tally={"program": ["cam2"], "preview": ["cam1"]})
        await light.until("TALLY-PVW 1", "TALLY-PGM 2")
        assert "TALLY-TRS" not in light.texts                                      # a cut
        await fake.change(program="cam5", preview="cam2", tally={"program": ["cam5", "cam2"], "preview": ["cam2"]},
                          transition={"active": True, "kind": "fade", "durationMs": 500, "from": "cam2"})
        await light.until("TALLY-PVW 2", "TALLY-PGM 5", "TALLY-TRS")
        await fake.change(tally={"program": ["cam5"], "preview": ["cam2"]},
                          transition={"active": False, "kind": "fade", "durationMs": 500})
        await light.until("TALLY-TRS", "TALLY-PVW 2", "TALLY-PGM 5")               # the whole state puts it back
        assert fake.got[0] == {"type": "hello", "client": "strih-tally"}
    scenario(vs("cam1", "cam2", ["cam1"], ["cam2"]), body)


def test_a_missed_change_is_made_up_by_the_whole_state():
    async def body(fake, tally, light):
        await light.until("TALLY-PVW 2", "TALLY-PGM 1")
        fake.state = {**fake.state, "program": "cam4", "tally": {"program": ["cam4"], "preview": ["cam2"]}}
        await fake.change(skip=1, fades={"sourcesMs": 100})                        # the one before it never came
        await light.until("TALLY-PGM 4")
        assert {"type": "state"} in fake.got
    scenario(vs("cam1", "cam2", ["cam1"], ["cam2"]), body)


def test_silence_means_a_dead_connection_then_gray(monkeypatch):
    monkeypatch.setattr(st, "VSWITCHER_SILENT_S", 0.3)

    async def body(fake, tally, light):
        await light.until("TALLY-PVW 2", "TALLY-PGM 1")
        fake.alive = False
        async with asyncio.timeout(5):
            while len(fake.conns) < 2:                                             # connected again by itself
                await asyncio.sleep(0.01)
        fake.handler = None

        async def refuse(ws):
            await ws.close()
        for ws in fake.conns:
            await ws.close()
        tally.vswitcher_url = "ws://127.0.0.1:1"
        await light.until("TALLY-PVW 0", "TALLY-PGM 0")
        assert not tally.obs_connected
        assert "vswitcher is not connected" in tally.status_json()["problems"][0]
    scenario(vs("cam1", "cam2", ["cam1"], ["cam2"]), body, obs_loss_s=0.6)


def test_state_keeps_its_form_and_names_the_source():
    async def body(fake, tally, light):
        await light.until("TALLY-PVW 2", "TALLY-PGM 3")
        s, api = tally.state_json(), tally.status_json()
        assert (s["pgm"], s["pvw"], s["program_scene"], s["preview_scene"]) == (3, 2, "Moderatori", "Cam 2")
        assert s["obs_connected"] is True and s["studio_mode"] is True and s["camera_inputs"] == 7
        assert s["source"] == api["source"] == "vswitcher" and api["health"] == "ok"
        old = st.Tally("ws://127.0.0.1:1")
        assert set(old.state_json()) == set(s) and old.state_json()["source"] == "obs"
    scenario(vs("moderatori", "cam2", ["cam3"], ["cam2"]), body)

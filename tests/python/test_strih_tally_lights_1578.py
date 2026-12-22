"""issue 1578 v3, strih side: the light list from v3 JOINs, duplicate tally ids, and the OTA update
of an older WiFi light (owner 8.12.2026: never started on program/preview, once per light per hour,
TEST and EVENT alike, the password on stdin)."""
import asyncio
import json
import logging
import os
import sys
import time
import urllib.request

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally_decision as d  # noqa: E402

# ---- the pure rules -------------------------------------------------------------------------------


def test_parse_join_reads_the_v3_fields_and_tolerates_older_lights():
    assert d.parse_join("JOIN ESP-61B812-4 id=4 src=dip fw=3") == ("ESP-61B812-4", {"id": 4, "src": "dip", "fw": 3})
    assert d.parse_join("JOIN ESP-DE3852-7") == ("ESP-DE3852-7", {})
    assert d.parse_join("JOIN x id=abc src=wifi fw=3x junk=1") == ("x", {})
    assert d.parse_join("JOIN") == ("", {})


def test_a_cambox_usb_bridge_is_not_a_light():
    assert d.is_bridge("cam3-usb") and not d.is_bridge("ESP-61B812-3")


def test_duplicate_ids_name_every_light_that_claims_the_id():
    lights = [{"name": "a", "ip": "10.0.0.1", "id": 3}, {"name": "b", "ip": "10.0.0.2", "id": 3},
              {"name": "c", "ip": "10.0.0.3", "id": 4}, {"name": "d", "ip": "10.0.0.4"}]
    assert d.duplicate_ids(lights) == {3: ["a (10.0.0.1)", "b (10.0.0.2)"]}
    assert d.duplicate_ids(lights[2:]) == {}


DIP3 = {"name": "ESP-1-5", "ip": "10.0.0.9", "id": 5, "src": "dip", "fw": 3}


@pytest.mark.parametrize("light,target,pgm,pvw,last,want", [
    (DIP3, 4, 1, 2, None, "go"),
    (DIP3, 4, 5, 2, None, "wait"),            # on program: never START an update
    (DIP3, 4, 1, 5, None, "wait"),            # on preview: the same
    (DIP3, 4, 1, 2, 100.0, "wait"),           # tried 10 min ago
    (DIP3, 4, 1, 2, -10000.0, "go"),          # tried over an hour ago
    (DIP3, 3, 1, 2, None, "never"),           # current
    (DIP3, None, 1, 2, None, "never"),        # no artifact on the box
    (dict(DIP3, fw=2), 4, 1, 2, None, "never"),   # pre-OTA firmware: USB only
    (dict(DIP3, fw=None), 4, 1, 2, None, "never"),
    (dict(DIP3, src="usb"), 4, 1, 2, None, "never"),  # its cambox updates it
])
def test_ota_verdict(light, target, pgm, pvw, last, want):
    assert d.ota_verdict(light, target, pgm, pvw, last, 700.0)[0] == want


def test_ota_verdict_has_no_rig_mode_input():
    """owner 8.12.2026: TEST and EVENT alike, so the rule takes no rig mode."""
    import inspect
    assert list(inspect.signature(d.ota_verdict).parameters) == ["light", "target", "pgm", "pvw", "last_try", "now"]
    assert d.OTA_EVERY_S == 3600.0


# ---- the service ----------------------------------------------------------------------------------

from websockets.asyncio.client import connect  # noqa: E402

import strih_tally  # noqa: E402
from test_strih_tally_service_1417 import FakeObs, start  # noqa: E402

FAKE_ESPOTA = '''import json, os
def serve(remote, local, rport, lport, password, filename, command=0):
    with open(os.environ["FAKE_OTA_LOG"], "a") as f:
        f.write(json.dumps([remote, local, rport, lport, password, os.path.basename(filename)]) + "\\n")
    print("Uploading....")
    print("Result: " + os.environ.get("FAKE_OTA_RESULT", "OK"))
    return 0 if os.environ.get("FAKE_OTA_RESULT", "OK") == "OK" else 1
'''


def _fwdir(tmp_path, ver=4):
    fw = tmp_path / "fw"
    (fw / "flasher").mkdir(parents=True)
    (fw / "FIRMWARE_VERSION").write_text(f"{ver}\n")
    (fw / "tally-firmware.bin").write_bytes(b"\xe9" * 64)
    (fw / "flasher" / "espota.py").write_text(FAKE_ESPOTA)
    return fw


def _get(port, path):
    return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=2).read())


def test_state_lists_the_lights_and_the_duplicate_ids(caplog):
    async def go():
        obs, t, srv, port = await start(FakeObs())
        caplog.set_level(logging.INFO, logger="strih-tally")
        async with connect(f"ws://127.0.0.1:{port}/") as a, connect(f"ws://127.0.0.1:{port}/") as b, \
                connect(f"ws://127.0.0.1:{port}/") as bridge:
            await a.send("JOIN ESP-1-3 id=3 src=dip fw=3")
            await b.send("JOIN ESP-2-3 id=3 src=usb fw=3")
            await bridge.send("JOIN cam3-usb")
            await asyncio.sleep(0.3)
            st = await asyncio.to_thread(_get, port, "/state")
            assert [lt["name"] for lt in st["lights"]] == ["ESP-1-3", "ESP-2-3"]
            assert st["lights"][0] == {"name": "ESP-1-3", "ip": "127.0.0.1", "id": 3, "src": "dip", "fw": 3}
            assert list(st["duplicate_ids"]) == ["3"]
            assert any("DUPLICATE tally id 3" in r.getMessage() for r in caplog.records)
            assert "127.0.0.1 ESP-1-3" in st["tallies"] and "127.0.0.1 cam3-usb" in st["tallies"]
        await asyncio.sleep(0.3)
        assert t.lights == {} and t.dups == {}
        assert any("no duplicate tally ids any more" in r.getMessage() for r in caplog.records)
        await t.stop(); srv.close(); obs.close()
    asyncio.run(go())


def _tally(tmp_path, monkeypatch, result="OK", pw="ota-pw-of-the-test"):
    monkeypatch.setenv("FAKE_OTA_LOG", str(tmp_path / "ota.log"))
    monkeypatch.setenv("FAKE_OTA_RESULT", result)
    t = strih_tally.Tally("ws://127.0.0.1:1", firmware_dir=str(_fwdir(tmp_path)), ota_password=pw, ota_port=9555)
    t.lights = {object(): {"name": "ESP-1-5", "ip": "10.0.0.9", "id": 5, "src": "dip", "fw": 3}}
    return t


def _ota_log(tmp_path):
    p = tmp_path / "ota.log"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_ota_waits_while_on_air_then_pushes_once_when_gray(tmp_path, monkeypatch):
    t = _tally(tmp_path, monkeypatch)
    t.state = (5, 2)
    asyncio.run(t.ota_round(1000.0))
    t.state = (1, 5)
    asyncio.run(t.ota_round(1001.0))
    assert _ota_log(tmp_path) == []
    t.state = (1, 2)
    asyncio.run(t.ota_round(1002.0))
    assert _ota_log(tmp_path) == [["10.0.0.9", "0.0.0.0", 8266, 9555, "ota-pw-of-the-test", "tally-firmware.bin"]]
    asyncio.run(t.ota_round(1010.0))           # still v3 (it has not rejoined): no retry within the hour
    asyncio.run(t.ota_round(1002.0 + 3599))
    assert len(_ota_log(tmp_path)) == 1
    asyncio.run(t.ota_round(1002.0 + 3601))
    assert len(_ota_log(tmp_path)) == 2


def test_a_failed_ota_is_logged_and_waits_an_hour(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch, result="FAIL")
    t.state = (1, 2)
    asyncio.run(t.ota_round(50.0))
    asyncio.run(t.ota_round(60.0))
    assert len(_ota_log(tmp_path)) == 1
    assert any("FAILED rc=1" in r.getMessage() and "next try after an hour" in r.getMessage() for r in caplog.records)


def test_no_password_means_no_ota(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch, pw="")
    t.state = (1, 2)
    asyncio.run(t.ota_round(50.0))
    assert _ota_log(tmp_path) == []
    assert any("no OTA password" in r.getMessage() for r in caplog.records)


def test_the_password_never_reaches_argv_or_the_log(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG, logger="strih-tally")
    seen = []
    real = asyncio.create_subprocess_exec

    async def spy(*args, **kw):
        seen.append(args)
        return await real(*args, **kw)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    t = _tally(tmp_path, monkeypatch)
    t.state = (1, 2)
    asyncio.run(t.ota_round(50.0))
    assert seen and all("ota-pw-of-the-test" not in a for a in seen[0])
    assert all("ota-pw-of-the-test" not in r.getMessage() for r in caplog.records)
    assert _ota_log(tmp_path)[0][4] == "ota-pw-of-the-test"


def test_a_hung_ota_is_killed_at_the_bound(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch)
    (tmp_path / "fw/flasher/espota.py").write_text("import time\ndef serve(*a, **k):\n    time.sleep(60)\n")
    monkeypatch.setattr(strih_tally, "OTA_TIMEOUT_S", 1.0)
    t.state = (1, 2)
    t0 = time.monotonic()
    asyncio.run(t.ota_round(50.0))
    assert time.monotonic() - t0 < 10
    assert any("no result after 1 s (killed)" in r.getMessage() for r in caplog.records)


def test_read_ota_password_and_target(tmp_path):
    conf = tmp_path / "c"
    conf.write_text("SSID=x\nOTA=a=b\n")  # airuleset:secret-ok a parser fixture value
    assert strih_tally.read_ota_password(str(conf)) == "a=b"
    assert strih_tally.read_ota_password(str(tmp_path / "none")) == ""
    fw = _fwdir(tmp_path, ver=7)
    assert strih_tally.read_target(str(fw)) == (7, str(fw / "tally-firmware.bin"))
    (fw / "flasher/espota.py").unlink()
    assert strih_tally.read_target(str(fw)) == (None, None)


def test_no_ota_before_the_tally_state_is_known(tmp_path, monkeypatch):
    """Review 8.12.2026: OBS never read yet = unknown, never taken for gray."""
    t = _tally(tmp_path, monkeypatch)
    assert t.state is None
    asyncio.run(t.ota_round(50.0))
    assert _ota_log(tmp_path) == [] and t.ota_tried == {}


# ---- tally#2 (20.12.2026): an OTA is done when the light joins with the new firmware, not on espota rc 0 -----


def _ota_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("OTA ")]


async def _join(t, text, ip="10.0.0.9"):
    """One light's connection through the real relay handler: it sends `text` and leaves."""
    class Conn:
        remote_address = (ip, 1)

        async def send(self, _text):
            pass

        async def close(self):
            pass

        async def __aiter__(self):
            yield text
    await t.handler(Conn())


def test_espota_rc_0_alone_is_not_a_done_ota(tmp_path, monkeypatch, caplog):
    """Light C, 20.12.2026: espota ended with rc 0, the light never took the image."""
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch)
    t.state = (1, 2)

    async def go():
        await t.ota_round(50.0)
        assert not [m for m in _ota_lines(caplog) if " done: " in m]
        await _join(t, "JOIN ESP-1-5 id=5 src=dip fw=3")      # back, still on the old firmware
        t.ota_expire(time.monotonic() + strih_tally.OTA_CONFIRM_S - 5)
        assert not [m for m in _ota_lines(caplog) if "FAILED" in m]
        t.ota_expire(time.monotonic() + strih_tally.OTA_CONFIRM_S + 1)
        t.ota_expire(time.monotonic() + strih_tally.OTA_CONFIRM_S + 9)
    asyncio.run(go())
    assert not [m for m in _ota_lines(caplog) if " done: " in m]
    failed = [m for m in _ota_lines(caplog) if "FAILED" in m]
    assert len(failed) == 1 and "ESP-1-5 10.0.0.9" in failed[0] and "v4" in failed[0]


def test_an_ota_is_done_when_the_light_joins_with_the_new_firmware(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch)
    t.state = (1, 2)

    async def go():
        await t.ota_round(50.0)
        await _join(t, "JOIN ESP-2-6 id=6 src=dip fw=4", ip="10.0.0.10")   # another light
        assert not [m for m in _ota_lines(caplog) if " done: " in m]
        await _join(t, "JOIN ESP-1-5 id=5 src=dip fw=4")
        t.ota_expire(time.monotonic() + strih_tally.OTA_CONFIRM_S + 1)
    asyncio.run(go())
    done = [m for m in _ota_lines(caplog) if " done: " in m]
    assert len(done) == 1 and "ESP-1-5 10.0.0.9" in done[0] and "v4" in done[0]
    assert not [m for m in _ota_lines(caplog) if "FAILED" in m]


def test_a_light_that_joins_before_espota_returns_is_done(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch)
    started = tmp_path / "started"
    (tmp_path / "fw/flasher/espota.py").write_text(
        "import time\ndef serve(*a, **k):\n    open(%r, 'w').close()\n    time.sleep(1)\n    return 0\n" % str(started))
    t.state = (1, 2)

    async def go():
        push = asyncio.create_task(t.ota_round(50.0))
        for _ in range(200):
            if started.exists():
                break
            await asyncio.sleep(0.02)
        await _join(t, "JOIN ESP-1-5 id=5 src=dip fw=4")
        await push
        t.ota_expire(time.monotonic() + strih_tally.OTA_CONFIRM_S + 1)
    asyncio.run(go())
    assert len([m for m in _ota_lines(caplog) if " done: " in m]) == 1
    assert not [m for m in _ota_lines(caplog) if "FAILED" in m]


def test_a_failed_push_and_an_off_leave_no_open_wait(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch, result="FAIL")
    t.state = (1, 2)
    asyncio.run(t.ota_round(50.0))
    assert t.ota_pending == {}
    t.ota_expire(time.monotonic() + strih_tally.OTA_CONFIRM_S + 1)
    assert len([m for m in _ota_lines(caplog) if "FAILED" in m]) == 1   # espota's own failure, said once

    monkeypatch.setenv("FAKE_OTA_RESULT", "OK")

    async def go():
        await t.ota_round(50.0 + 3601)
        await t.set_on(False)
    asyncio.run(go())
    t.ota_expire(time.monotonic() + strih_tally.OTA_CONFIRM_S + 1)
    assert len([m for m in _ota_lines(caplog) if "FAILED" in m]) == 1


@pytest.mark.parametrize("end", ["return 1", "time.sleep(60)"])
def test_a_confirmed_light_is_never_reported_failed(tmp_path, monkeypatch, caplog, end):
    """Review 22.12.2026: the light took the image, espota lost its last answer (rc 1 or a hang)."""
    caplog.set_level(logging.INFO, logger="strih-tally")
    monkeypatch.setattr(strih_tally, "OTA_TIMEOUT_S", 2.0)
    t = _tally(tmp_path, monkeypatch)
    started = tmp_path / "started"
    (tmp_path / "fw/flasher/espota.py").write_text(
        "import time\ndef serve(*a, **k):\n    open(%r, 'w').close()\n    time.sleep(1)\n    %s\n" % (str(started), end))
    t.state = (1, 2)

    async def go():
        push = asyncio.create_task(t.ota_round(50.0))
        for _ in range(200):
            if started.exists():
                break
            await asyncio.sleep(0.02)
        await _join(t, "JOIN ESP-1-5 id=5 src=dip fw=4")
        await push
    asyncio.run(go())
    assert len([m for m in _ota_lines(caplog) if " done: " in m]) == 1
    assert not [m for m in _ota_lines(caplog) if "FAILED" in m]
    assert t.ota_pending == {}


def test_an_off_says_that_an_ota_stays_unconfirmed(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch)
    t.state = (1, 2)

    async def go():
        await t.ota_round(50.0)
        await t.set_on(False)
    asyncio.run(go())
    assert t.ota_pending == {}
    assert [m for m in _ota_lines(caplog) if "unconfirmed" in m and "ESP-1-5 10.0.0.9" in m]

"""issue 1587 (owner 10.12.2026), strih side: a v4 light names its board in its JOIN; an ESP32-S3 WiFi
light (src nvs / none) is updated over the air with ITS image and the esp32 core's espota (SHA-256
auth, one more serve() argument), an ESP8266 one exactly as before."""
import asyncio
import json
import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally_decision as d  # noqa: E402

# ---- the pure rules -------------------------------------------------------------------------------


def test_parse_join_reads_the_board_and_the_s3_id_sources():
    assert d.parse_join("JOIN ESP-A1B2C3-6 id=6 src=nvs fw=4 board=esp32s3") == (
        "ESP-A1B2C3-6", {"id": 6, "src": "nvs", "fw": 4, "board": "esp32s3"})
    assert d.parse_join("JOIN ESP-A1B2C3-0 id=0 src=none fw=4 board=esp32s3")[1]["src"] == "none"
    assert d.parse_join("JOIN x board=ESP32 src=wlan id=٣ fw=4")[1] == {"fw": 4}  # junk is left out


def test_a_light_without_a_board_is_an_esp8266():
    assert d.light_board({"fw": 3, "src": "dip"}) == "esp8266"
    assert d.light_board({"board": "esp32s3"}) == "esp32s3"


S3 = {"name": "ESP-A1B2C3-6", "ip": "10.0.0.6", "id": 6, "src": "nvs", "fw": 4, "board": "esp32s3"}


@pytest.mark.parametrize("light,want", [
    (S3, "go"),                                       # stored id, on its WiFi
    (dict(S3, src="none", id=0), "go"),               # never assigned: still a WiFi light
    (dict(S3, src="usb"), "never"),                   # on a cambox: the cambox updates it
    (dict(S3, board="esp32c3"), "go"),                # tally#2: the C3 ring light has its OTA image
    (dict(S3, board="esp32c6"), "never"),             # a board this firmware has no image for
    (dict(S3, src=None), "never"),
    (dict(S3, fw=5), "never"),                        # current
])
def test_ota_verdict_for_the_s3(light, want):
    assert d.ota_verdict(light, 5, 1, 2, None, 700.0)[0] == want


def test_an_s3_on_program_waits_like_any_light():
    assert d.ota_verdict(S3, 5, 6, 2, None, 700.0)[0] == "wait"
    assert d.ota_verdict(S3, 5, 1, 6, None, 700.0)[0] == "wait"


def test_each_board_has_its_ota_image_and_espota():
    assert d.OTA_IMAGES == {"esp8266": ("tally-firmware.bin", "flasher"),
                            "esp32s3": ("tally-firmware-esp32s3-ota.bin", "flasher/esp32s3"),
                            "esp32c3": ("tally-firmware-esp32c3-ota.bin", "flasher/esp32s3")}


# ---- the service ----------------------------------------------------------------------------------

import strih_tally  # noqa: E402

ESPOTA_8266 = '''import json, os
def serve(remote, local, rport, lport, password, filename, command=0):
    with open(os.environ["FAKE_OTA_LOG"], "a") as f:
        f.write(json.dumps(["esp8266", remote, local, rport, lport, password, os.path.basename(filename)]) + "\\n")
    print("Result: OK")
    return 0
'''
# the esp32 core 3.3.13 espota.serve signature (tools/espota.py); like the real one, serve() reads the
# module globals TIMEOUT / PROGRESS that only its own main() defines (a NameError when nobody sets them)
ESPOTA_32 = '''import json, os
def serve(remote_addr, local_addr, remote_port, local_port, password, md5_target, filename, command=0):
    assert (TIMEOUT, PROGRESS) == (10, False)
    with open(os.environ["FAKE_OTA_LOG"], "a") as f:
        f.write(json.dumps(["esp32", remote_addr, local_addr, remote_port, local_port, password, md5_target,
                            os.path.basename(filename)]) + "\\n")
    print("Result: OK")
    return 0
'''


FAKE_PW = "word-of-the-test"  # the OTA credential the fake espota must receive on its stdin


def _fwdir(tmp_path, s3=True):
    fw = tmp_path / "fw"
    (fw / "flasher" / "esp32s3").mkdir(parents=True)
    (fw / "FIRMWARE_VERSION").write_text("5\n")
    (fw / "tally-firmware.bin").write_bytes(b"\xe9" * 64)
    (fw / "flasher" / "espota.py").write_text(ESPOTA_8266)
    if s3:
        (fw / "tally-firmware-esp32s3-ota.bin").write_bytes(b"\xe9" * 64)
        (fw / "flasher" / "esp32s3" / "espota.py").write_text(ESPOTA_32)
    return fw


def _tally(tmp_path, monkeypatch, lights, s3=True):
    monkeypatch.setenv("FAKE_OTA_LOG", str(tmp_path / "ota.log"))
    t = strih_tally.Tally("ws://127.0.0.1:1", firmware_dir=str(_fwdir(tmp_path, s3)), ota_password=FAKE_PW,
                          ota_port=9556)
    t.lights = {object(): lt for lt in lights}
    t.state = (1, 2)
    return t


def _log(tmp_path):
    p = tmp_path / "ota.log"
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


def test_an_s3_is_pushed_its_own_image_with_the_esp32_espota(tmp_path, monkeypatch):
    t = _tally(tmp_path, monkeypatch, [S3])
    asyncio.run(t.ota_round(50.0))
    assert _log(tmp_path) == [["esp32", "10.0.0.6", "0.0.0.0", 8266, 9556, FAKE_PW, False,
                               "tally-firmware-esp32s3-ota.bin"]]


def test_an_esp8266_is_pushed_exactly_as_before(tmp_path, monkeypatch):
    old = {"name": "ESP-1-5", "ip": "10.0.0.5", "id": 5, "src": "dip", "fw": 3}
    t = _tally(tmp_path, monkeypatch, [old])
    asyncio.run(t.ota_round(50.0))
    assert _log(tmp_path) == [["esp8266", "10.0.0.5", "0.0.0.0", 8266, 9556, FAKE_PW, "tally-firmware.bin"]]


def test_an_artifact_without_the_s3_image_never_pushes_and_says_so(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="strih-tally")
    t = _tally(tmp_path, monkeypatch, [S3], s3=False)
    asyncio.run(t.ota_round(50.0))
    assert _log(tmp_path) == [] and t.ota_tried == {}
    assert any("no esp32s3 OTA image" in r.getMessage() for r in caplog.records)


def test_ota_image_needs_the_image_and_its_espota(tmp_path):
    fw = _fwdir(tmp_path)
    assert strih_tally.ota_image(str(fw), "esp32s3") == (str(fw / "tally-firmware-esp32s3-ota.bin"),
                                                         str(fw / "flasher/esp32s3"))
    assert strih_tally.ota_image(str(fw), "esp8266") == (str(fw / "tally-firmware.bin"), str(fw / "flasher"))
    assert strih_tally.ota_image(str(fw), "esp32c3") is None
    (fw / "flasher/esp32s3/espota.py").unlink()
    assert strih_tally.ota_image(str(fw), "esp32s3") is None


def test_the_join_board_reaches_the_light_list_and_the_relay(caplog):
    from websockets.asyncio.client import connect
    from test_strih_tally_service_1417 import FakeObs, start

    async def go():
        obs, t, srv, port = await start(FakeObs())
        caplog.set_level(logging.INFO, logger="strih-tally")
        async with connect(f"ws://127.0.0.1:{port}/") as a, connect(f"ws://127.0.0.1:{port}/") as other:
            await a.send("JOIN ESP-A1B2C3-6 id=6 src=nvs fw=4 board=esp32s3")
            await asyncio.sleep(0.3)
            (lt,) = list(t.lights.values())
            assert lt == {"name": "ESP-A1B2C3-6", "ip": "127.0.0.1", "id": 6, "src": "nvs", "fw": 4,
                          "board": "esp32s3"}
            texts = []
            while True:
                try:
                    texts.append(await asyncio.wait_for(other.recv(), 0.5))
                except asyncio.TimeoutError:
                    break
            assert "JOIN ESP-A1B2C3-6 id=6 src=nvs fw=4 board=esp32s3" in texts
        await t.stop(); srv.close(); obs.close()
    asyncio.run(go())

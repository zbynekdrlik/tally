"""tally#5: dcontroller's rig-service contract v2 (machine + on/off) on strih-tally and cambox-tally."""
import asyncio
import json
import os
import pty
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from websockets.asyncio.client import connect

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import cambox_tally  # noqa: E402
import rig_contract  # noqa: E402
import strih_tally  # noqa: E402


# --- the machine (contract section 2) -------------------------------------------------------------------

def test_the_mediabox_machine_file_wins_and_only_rig_ipv4_addresses_are_kept(tmp_path):
    f = tmp_path / "machine.json"
    f.write_text(json.dumps({"name": "strih-snv", "venue": "snv",
                             "addresses": ["10.77.9.202", "127.0.0.1", "169.254.3.4", "fe80::1", "junk",
                                           "192.168.70.12", "10.77.9.202"]}))
    machine, where = rig_contract.read_machine(str(f), "from-config", ["10.0.0.9"])
    assert machine == {"name": "strih-snv", "addresses": ["10.77.9.202", "192.168.70.12"]}
    assert where == str(f)


def test_without_the_file_the_services_own_config_names_the_machine(tmp_path):
    machine, where = rig_contract.read_machine(str(tmp_path / "none.json"), "cam3", ["10.77.9.13"])
    assert machine == {"name": "cam3", "addresses": ["10.77.9.13"]}
    assert where == "the service's own config"


def test_no_file_and_no_config_means_no_machine_never_the_hostname(tmp_path):
    assert rig_contract.read_machine(str(tmp_path / "none.json"), None, []) == (None, "none")


def test_a_machine_file_without_a_name_is_not_used(tmp_path):
    f = tmp_path / "machine.json"
    f.write_text(json.dumps({"addresses": ["10.77.9.1"]}))
    assert rig_contract.read_machine(str(f), None, []) == (None, "none")


def test_stamp_adds_the_v2_fields_and_leaves_out_an_unknown_machine():
    st = rig_contract.stamp({"app": "x", "health": "ok"}, None, "off")
    assert st == {"app": "x", "health": "ok", "contract": 2, "state": "off", "switchable": True}
    st = rig_contract.stamp({"app": "x"}, {"name": "cam1", "addresses": []}, "on")
    assert st["machine"] == {"name": "cam1", "addresses": []} and st["state"] == "on"


# --- on/off kept across a restart (section 3) -----------------------------------------------------------

def test_the_state_file_keeps_off_and_a_broken_one_is_set_aside(tmp_path):
    p = tmp_path / "state.json"
    sf = rig_contract.StateFile(str(p))
    assert sf.load() == "on"
    sf.save("off")
    assert rig_contract.StateFile(str(p)).load() == "off"
    p.write_text("{not json")
    assert rig_contract.StateFile(str(p)).load() == "on"
    assert (tmp_path / "state.json.bad").read_text() == "{not json"
    p.write_text(json.dumps({"state": "maybe"}))
    assert rig_contract.StateFile(str(p)).load() == "on"


def test_without_a_state_directory_an_off_is_refused():
    sw = rig_contract.Switch(rig_contract.StateFile(None), lambda s: None)
    with pytest.raises(rig_contract.Refused, match="restart"):
        sw.set("off", "test")
    assert sw.state == "on"


def test_a_refused_apply_keeps_the_old_state_on_disk(tmp_path):
    p = tmp_path / "state.json"

    def apply(state):
        raise rig_contract.Refused("would cut the box off")

    sw = rig_contract.Switch(rig_contract.StateFile(str(p)), apply)
    with pytest.raises(rig_contract.Refused, match="cut the box"):
        sw.set("off", "test")
    assert sw.state == "on" and rig_contract.StateFile(str(p)).load() == "on"


def test_a_change_is_logged_with_its_caller(tmp_path, caplog):
    applied = []
    sw = rig_contract.Switch(rig_contract.StateFile(str(tmp_path / "s.json")), applied.append)
    with caplog.at_level("INFO", logger="rig-contract"):
        sw.set("off", "10.77.9.5 (dcontroller)")
        sw.set("off", "10.77.9.5 (dcontroller)")
    assert applied == ["off"]
    assert "state on -> off by 10.77.9.5 (dcontroller)" in caplog.text
    assert "already off" in caplog.text


# --- the HTTP API ---------------------------------------------------------------------------------------

def _http(port, method, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"User-Agent": "pytest-dcontroller"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


@pytest.fixture
def api(tmp_path):
    gate = threading.Event()
    gate.set()
    seen = []

    def apply(state):
        gate.wait(5)
        seen.append(state)

    sw = rig_contract.Switch(rig_contract.StateFile(str(tmp_path / "state.json")), apply)
    srv = rig_contract.ContractServer("127.0.0.1", 0, lambda: rig_contract.stamp({"app": "t", "health": "ok"},
                                                                                None, sw.state), sw).start()
    yield srv, sw, gate, seen
    gate.set()
    srv.close()


def test_put_state_answers_202_with_the_status_read_back(api):
    srv, sw, _, seen = api
    assert _http(srv.port, "GET", "/api/status") == (200, {"app": "t", "health": "ok", "contract": 2,
                                                          "state": "on", "switchable": True})
    code, body = _http(srv.port, "PUT", "/api/state", {"state": "off"})
    assert code == 202 and body["state"] == "off" and seen == ["off"]
    code, body = _http(srv.port, "PUT", "/api/state", {"state": "on"})
    assert code == 202 and body["state"] == "on"


@pytest.mark.parametrize("raw, why", [(b"{nope", "not JSON"), (b'{"state": "standby"}', 'must be "on" or "off"'),
                                      (b"[]", 'must be "on" or "off"')])
def test_put_state_refuses_a_bad_body_with_400(api, raw, why):
    srv, sw, _, seen = api
    code, body = _http(srv.port, "PUT", "/api/state", raw=raw)
    assert code == 400 and why in body["error"] and seen == [] and sw.state == "on"


def test_unknown_paths_answer_404(api):
    srv = api[0]
    assert _http(srv.port, "GET", "/api/config")[0] == 404
    assert _http(srv.port, "PUT", "/api/status", {"state": "off"})[0] == 404


def test_a_second_change_while_one_runs_gets_409_and_nothing_queues(api):
    srv, sw, gate, seen = api
    gate.clear()
    first = {}
    t = threading.Thread(target=lambda: first.update(r=_http(srv.port, "PUT", "/api/state", {"state": "off"})))
    t.start()
    deadline = time.monotonic() + 5
    while not sw._busy.locked() and time.monotonic() < deadline:
        time.sleep(0.01)
    code, body = _http(srv.port, "PUT", "/api/state", {"state": "on"})
    assert code == 409 and "another" in body["error"]
    gate.set()
    t.join(5)
    assert first["r"][0] == 202 and seen == ["off"] and sw.state == "off"


# --- strih-tally: off = no relay, no OBS ----------------------------------------------------------------

def test_strih_tally_off_closes_the_relay_and_on_opens_it_again():
    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        t.machine = {"name": "strih-snv", "addresses": ["10.77.9.202"]}
        srv = await t.start_server("127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        light = await connect(f"ws://127.0.0.1:{port}/")
        await light.send("JOIN ESP-61B812-1 id=1 src=dip fw=11")
        await asyncio.sleep(0.2)
        assert t.contract_status()["state"] == "on" and t.contract_status()["machine"]["name"] == "strih-snv"
        await t.set_on(False)
        await asyncio.wait_for(light.wait_closed(), 3)
        st = t.contract_status()
        assert st["state"] == "off" and st["health"] == "ok" and st["links"] == [] and st["problems"] == []
        assert st["contract"] == 2 and st["switchable"] is True
        assert t._tasks == [] and not t.lights and not t.clients
        with pytest.raises(OSError):
            await connect(f"ws://127.0.0.1:{port}/", open_timeout=1)
        await t.set_on(True)
        async with connect(f"ws://127.0.0.1:{port}/") as again:
            assert await asyncio.wait_for(again.recv(), 3) == "TALLY-PVW 0"
        assert t.contract_status()["state"] == "on"
        await t.close()
    asyncio.run(go())


def test_strih_tally_started_off_opens_no_relay():
    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        t.on = False
        assert await t.start_server("127.0.0.1", 0) is None
        assert t._server is None and t._tasks == []
        await t.close()
    asyncio.run(go())


def test_strih_tally_switches_through_the_contract_api(tmp_path):
    """The API thread switches the asyncio service and reads it back; off is kept in state.json."""
    async def go():
        args = strih_tally_args(tmp_path)
        loop = asyncio.get_running_loop()
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        api = strih_tally.start_contract(t, loop, args)
        srv = await t.start_server("127.0.0.1", 0)
        assert srv is not None
        code, body = await asyncio.to_thread(_http, api.port, "PUT", "/api/state", {"state": "off"})
        assert code == 202 and body["state"] == "off" and body["app"] == "strih-tally"
        assert t._server is None and json.loads((tmp_path / "state.json").read_text()) == {"state": "off"}
        api.close()
        # a restart: the kept off opens no relay
        t2 = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        api2 = strih_tally.start_contract(t2, loop, args)
        assert t2.on is False and await t2.start_server("127.0.0.1", 0) is None
        code, body = await asyncio.to_thread(_http, api2.port, "GET", "/api/status")
        assert code == 200 and body["state"] == "off"
        api2.close()
        await t.close()
        await t2.close()
    asyncio.run(go())


def strih_tally_args(tmp_path):
    import argparse
    p = argparse.ArgumentParser()
    rig_contract.add_arguments(p)
    return p.parse_args(["--api-host", "127.0.0.1", "--api-port", "0", "--state-file", str(tmp_path / "state.json")])


# --- cambox-tally: off = the tty closed, the relay left -------------------------------------------------

def test_the_cambox_status_warns_only_when_a_light_runs_without_the_relay():
    k = cambox_tally.Keeper(4, None, {})
    k.info = {"fw": 11, "board": "esp32s3", "letter": "C", "id": 4, "src": "usb"}
    body = cambox_tally.status_body("r", "sha256:x", True, 4, "/dev/ttyACM0", k, False)
    assert body["health"] == "warn" and "relay" in body["problems"][0]
    assert body["light"] == {"tty": "/dev/ttyACM0", "board": "esp32s3", "fw": 11, "letter": "C", "id": 4, "src": "usb"}
    assert body["links"][0]["to"] == "cam4" and body["links"][0]["detail"] == "unknown"
    k.on_relay("TALLY-PGM 4")
    body = cambox_tally.status_body("r", "sha256:x", True, 4, "/dev/ttyACM0", k, True)
    assert body["health"] == "ok" and body["links"][0]["detail"] == "program" and body["relay_connected"]
    # no light on USB: fine (a hand camera's cambox), no link
    body = cambox_tally.status_body("r", "sha256:x", True, 4, None, k, False)
    assert body["health"] == "ok" and body["light"] is None and body["links"] == []
    # off: holds nothing
    body = cambox_tally.status_body("r", "sha256:x", False, 4, "/dev/ttyACM0", k, True)
    assert body["health"] == "ok" and body["light"] is None and not body["relay_connected"]


def test_the_gate_refuses_when_the_loop_does_not_take_the_change():
    g = cambox_tally.Gate("on")
    with pytest.raises(rig_contract.Refused, match="did not take off"):
        g.request("off", timeout=0.2)
    assert g.want == "on"


def test_the_cambox_loop_lets_go_of_the_light_when_off_and_takes_it_again_when_on(tmp_path):
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    args = type("A", (), {"host": "127.0.0.1", "port": _refusing_port(), "name": "cam4-usb", "device": dev,
                          "glob": None, "id": 4, "firmware_dir": str(tmp_path / "nofw"), "conf": None})()
    gate = cambox_tally.Gate("on")
    last = {}
    threading.Thread(target=cambox_tally.run, args=(args, gate, lambda b: last.update(b=b)), daemon=True).start()

    def wait_for(pred, what):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if pred(last.get("b")):
                return
            time.sleep(0.05)
        raise AssertionError(f"{what}: {last.get('b')}")

    wait_for(lambda b: b and b["light"] and b["light"]["tty"] == dev, "the light opened")
    gate.request("off", timeout=5)
    assert last["b"]["light"] is None and not last["b"]["relay_connected"]
    assert _tty_closed(dev)
    gate.request("on", timeout=5)
    wait_for(lambda b: b and b["light"] and b["light"]["tty"] == dev, "the light opened again")
    os.close(master)
    os.close(slave)


def _refusing_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _tty_closed(dev):
    """No fd of this process holds `dev` any more (besides the test's own slave fd)."""
    held = 0
    for fd in os.listdir("/proc/self/fd"):
        try:
            if os.readlink(f"/proc/self/fd/{fd}") == dev:
                held += 1
        except OSError:
            continue
    return held == 1


def test_the_cambox_unit_keeps_its_state_and_the_release_carries_the_contract_module():
    unit = (REPO / "systemd/cambox-tally.service").read_text()
    assert "\nStateDirectory=cambox-tally\n" in unit
    assert "scripts/rig_contract.py" in (REPO / "scripts/package-release.sh").read_text()
    assert "\nStateDirectory=strih-tally\n" in (REPO / "systemd/strih-tally.service.in").read_text()


# --- review 15.12.2026: on/off must never disagree with what runs ---------------------------------------

def test_a_failed_on_leaves_the_service_off_and_a_retry_really_starts_it():
    """The relay port taken while the service was off: the on fails, the service stays off (not "on" with
    no relay), and a later on (port free again) starts the relay."""
    import socket

    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        srv = await t.start_server("127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        await t.set_on(False)
        squatter = socket.socket()
        squatter.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        squatter.bind(("127.0.0.1", port))
        squatter.listen()
        with pytest.raises(OSError):
            await t.set_on(True)
        assert t.on is False and t._tasks == [] and t._server is None
        assert t.contract_status()["state"] == "off"
        squatter.close()
        await t.set_on(True)
        assert t.on is True and t._server is not None and len(t._tasks) == 4
        await t.close()
    asyncio.run(go())


def test_off_during_an_ota_push_kills_the_espota_child(tmp_path):
    """Off cancels the OTA loop: the espota child must die with it (nothing sent to the rig)."""
    fw = tmp_path / "fw"
    (fw / "flasher").mkdir(parents=True)
    pidfile = tmp_path / "espota.pid"
    (fw / "flasher" / "espota.py").write_text(
        "import os, time\ndef serve(*a, **k):\n    open(%r, 'w').write(str(os.getpid()))\n    time.sleep(60)\n"
        % str(pidfile))
    (fw / "tally-firmware.bin").write_bytes(b"\xe9" * 64)

    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1, firmware_dir=str(fw), ota_password="pw")
        push = asyncio.create_task(t.ota_push({"name": "ESP-1", "ip": "127.0.0.1"}, str(fw / "tally-firmware.bin"),
                                              12, str(fw / "flasher")))
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                break
            await asyncio.sleep(0.05)
        pid = int(pidfile.read_text())
        push.cancel()
        with pytest.raises(asyncio.CancelledError):
            await push
        return pid

    pid = asyncio.run(go())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _alive(pid):
        time.sleep(0.05)
    assert not _alive(pid), "the espota child still runs after the OTA loop was cancelled"


def _alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split(")")[-1].split()[0] != "Z"
    except FileNotFoundError:
        return False


def test_an_off_that_lands_while_the_relay_starts_wins():
    """A PUT off during start_server's await: the start finishes first, then the off stops everything."""
    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        start = asyncio.create_task(t.start_server("127.0.0.1", 0))
        await asyncio.sleep(0)  # start_server is inside its await now
        await t.set_on(False)
        await start
        assert t.on is False and t._tasks == [] and t._server is None
        await t.close()
    asyncio.run(go())


def test_no_switch_after_the_service_began_to_stop():
    async def go():
        t = strih_tally.Tally("ws://127.0.0.1:9", retry_s=0.1)
        await t.start_server("127.0.0.1", 0)
        await t.close()
        with pytest.raises(rig_contract.Refused, match="stopping"):
            await t.set_on(False)
        assert t._server is None and t._tasks == []
    asyncio.run(go())

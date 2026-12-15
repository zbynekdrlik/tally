"""issue 1578 v3: cambox-tally keeps the light on its USB current -- VERSION?, the flash rules
(owner 8.12.2026: never start while the camera shows program/preview, TEST and EVENT alike, recovery
flash of a silent light, one failed flash per device per hour), SET-WIFI / SET-OTA / SET-ID."""
import pytest
import importlib.util
import os
import pty
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "cambox_tally.py"
spec = importlib.util.spec_from_file_location("cambox_tally", SCRIPT)
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)

V2 = "VERSION 2 wifi=set id=3"
V3 = "VERSION 3 wifi=set id=4 src=usb ota=set"
CONF = {"SSID": "venue", "PASSWORD": "pw", "OTA": "ota-pw"}


def keeper(target=3, cam=4, conf=None):
    return ct.Keeper(cam, target, CONF if conf is None else conf)


def test_parse_version_reads_v2_and_v3_lines():
    # issue 1587: + board, esp8266 for every light before v4; + letter, None before v5
    # issue 1595: + wififp, None before v11
    assert ct.parse_version(V2) == {"fw": 2, "wifi": "set", "id": 3, "src": "dip", "ota": "none", "board": "esp8266",
                                    "letter": None, "wififp": None}
    assert ct.parse_version(V3 + "\r") == {"fw": 3, "wifi": "set", "id": 4, "src": "usb", "ota": "set",
                                           "board": "esp8266", "letter": None, "wififp": None}
    assert ct.parse_version("[link] wifi=up") is None
    assert ct.parse_version("VERSION x wifi=set id=1") is None


def test_camera_id_from_the_hostname():
    assert ct.camera_id("cam3") == 3 and ct.camera_id("CAM12") == 12
    assert ct.camera_id("strih-snv") is None and ct.camera_id("cam") is None


def test_a_new_light_is_asked_its_version_every_two_seconds():
    k = keeper()
    k.reset(100.0)
    assert k.lines(100.0) == [b"VERSION?\n"]
    assert k.lines(101.0) == []
    assert k.lines(102.0) == [b"VERSION?\n"]


def test_an_older_light_is_flashed_only_when_gray():
    k = keeper()
    k.reset(0.0)
    k.on_version(ct.parse_version(V2))
    assert k.flash_reason(1.0, "/dev/ttyUSB0") == "update v2 -> v3"
    for frame in ("TALLY-PVW 4", "TALLY-PGM 1"):
        k.on_relay(frame)
    assert "on air" in k.flash_blocked("/dev/ttyUSB0", 1.0)
    k.on_relay("TALLY-PVW 2")
    k.on_relay("TALLY-PGM 4")
    assert "on air" in k.flash_blocked("/dev/ttyUSB0", 2.0)
    k.on_relay("TALLY-PVW 0")
    k.on_relay("TALLY-PGM 1")
    assert k.flash_blocked("/dev/ttyUSB0", 2.5) is None  # gray: at once, no hold time


def test_no_rig_mode_gate_and_an_unknown_tally_state_blocks_a_flash():
    """Review 8.12.2026: an unknown state (service start, relay down) is never taken for gray."""
    src = SCRIPT.read_text()
    assert "rig-mode" not in src and "rig_mode" not in src and "EVENT" not in src.replace("TEST and EVENT alike", "")
    k = keeper()
    assert "unknown" in k.flash_blocked("/dev/ttyUSB0", 0.0)       # nothing from the relay yet
    k.on_relay("TALLY-PVW 0")
    assert k.flash_blocked("/dev/ttyUSB0", 0.0) is None
    k.on_relay("TALLY-PGM 4")
    k.relay_lost()
    assert "unknown" in k.flash_blocked("/dev/ttyUSB0", 0.0)       # relay down: what the light shows is unknown
    k.on_relay("JOIN cam9-usb")                                     # not a tally frame
    assert "unknown" in k.flash_blocked("/dev/ttyUSB0", 0.0)


def gray(k):
    k.on_relay("TALLY-PVW 0")
    k.on_relay("TALLY-PGM 0")
    return k


def test_a_silent_light_is_flashed_at_once_as_recovery():
    k = keeper()
    k.reset(10.0)
    assert k.flash_reason(100.0, "d") is None  # never asked yet: no verdict on silence
    assert k.lines(10.0) == [b"VERSION?\n"]
    assert k.flash_reason(10.0 + ct.VERSION_WAIT_S - 0.5, "d") is None
    assert k.flash_reason(10.0 + ct.VERSION_WAIT_S, "d").startswith("recovery")
    assert gray(k).flash_blocked("d", 10.0 + ct.VERSION_WAIT_S) is None


def test_a_current_light_or_no_firmware_installed_is_left_alone():
    k = keeper()
    k.reset(0.0)
    k.on_version(ct.parse_version(V3))
    assert k.flash_reason(100.0, "d") is None
    k2 = keeper(target=None)
    k2.reset(0.0)
    assert k2.flash_reason(100.0, "d") is None  # nothing to flash with: never a recovery attempt


def test_one_failed_flash_per_device_per_hour():
    k = gray(keeper())
    k.reset(0.0)
    k.flash_done("d", False, 50.0)
    assert "an hour" in k.flash_blocked("d", 50.0 + 3599)
    assert k.flash_blocked("other", 60.0) is None
    assert k.flash_blocked("d", 50.0 + 3600) is None


def test_a_flash_whose_light_comes_back_wrong_or_silent_counts_as_failed():
    k = keeper()
    k.reset(0.0)
    k.flash_done("d", True, 10.0)
    k.reset(11.0)  # the service reopens the tty after esptool
    assert k.on_version(ct.parse_version(V2)) == "flash-failed"
    k.flash_failed_after("d", 12.0)
    assert k.flash_blocked("d", 13.0) is not None
    k2 = keeper()
    k2.flash_done("d", True, 10.0)
    k2.reset(11.0)
    k2.lines(11.0)
    assert k2.flash_reason(11.0 + ct.VERSION_WAIT_S, "d").startswith("recovery")
    assert k2.flash_blocked("d", 11.0 + ct.VERSION_WAIT_S) is not None  # silent after a flash = failed
    k3 = keeper()
    k3.flash_done("d", True, 10.0)
    assert k3.on_version(ct.parse_version(V3)) is None


def test_wifi_ota_and_id_from_the_credential():
    k = keeper()
    k.reset(0.0)
    k.on_version(ct.parse_version("VERSION 3 wifi=none id=1 src=dip ota=none"))
    assert k.lines(1.0) == [b"SET-WIFI venue\tpw\n", b"SET-OTA ota-pw\n"]
    assert k.lines(1.5) == [b"VERSION?\n"]   # asked again at once: what it stored decides the next line
    k.on_version(ct.parse_version("VERSION 3 wifi=set id=1 src=dip ota=set"))
    assert k.lines(2.0) == [b"SET-ID 4\n"]
    assert k.lines(11.0) == []
    assert k.lines(12.0) == [b"SET-ID 4\n"]  # every ~10 s
    assert k.lines(200.0) == [b"SET-ID 4\n"]  # stored: never SET-WIFI / SET-OTA again this session


def test_a_stored_wifi_is_never_resent_on_a_stale_none():
    """Review 8.12.2026: each SET-WIFI is an EEPROM write + a WiFi reconnect on the light."""
    k = keeper()
    k.reset(0.0)
    k.on_version(ct.parse_version("VERSION 3 wifi=none id=1 src=dip ota=set"))
    sent = []
    for t in range(1, 600):
        sent += k.lines(float(t))
        if k.info is None and k.asked_at is not None:
            k.on_version(ct.parse_version("VERSION 3 wifi=set id=4 src=usb ota=set"))
    assert sent.count(b"SET-WIFI venue\tpw\n") == 1, sent
    assert sent.count(b"SET-OTA ota-pw\n") == 1, sent


def test_a_light_that_keeps_reading_none_is_retried_at_most_once_a_minute():
    k = keeper()
    k.reset(0.0)
    sent = []
    for t in range(0, 301):
        sent += k.lines(float(t))
        if k.info is None and k.asked_at is not None:
            k.on_version(ct.parse_version("VERSION 3 wifi=none id=1 src=dip ota=set"))
    assert 1 <= sent.count(b"SET-WIFI venue\tpw\n") <= 6, sent
    assert k.flash_reason(300.0, "d") is None   # re-asking never turns into a recovery flash


def test_set_ota_once_per_session_even_when_the_light_has_one():
    k = keeper()
    k.reset(0.0)
    k.on_version(ct.parse_version(V3))
    assert k.lines(1.0) == [b"SET-OTA ota-pw\n"]
    assert k.lines(1.5) == [b"VERSION?\n"]
    k.on_version(ct.parse_version(V3))
    assert k.lines(2.0) == [b"SET-ID 4\n"]
    assert k.lines(100.0) == [b"SET-ID 4\n"]
    k.reset(200.0)  # replugged: a new session
    k.on_version(ct.parse_version(V3))
    assert k.lines(201.0) == [b"SET-OTA ota-pw\n"]


def test_a_v2_light_gets_no_v3_lines_and_no_credential_no_secret_lines():
    k = keeper()
    k.reset(0.0)
    k.on_version(ct.parse_version("VERSION 2 wifi=none id=3"))
    assert k.lines(1.0) == [b"SET-WIFI venue\tpw\n"]
    k2 = keeper(cam=None, conf={})
    k2.reset(0.0)
    k2.on_version(ct.parse_version("VERSION 3 wifi=none id=1 src=dip ota=none"))
    assert k2.lines(1.0) == []


def test_read_conf_and_read_target(tmp_path):
    c = tmp_path / "c"
    c.write_text("SSID=a b\nPASSWORD=x=y\nOTA=\nJUNK=1\n")
    assert ct.read_conf(str(c)) == {"SSID": "a b", "PASSWORD": "x=y"}
    assert ct.read_conf(str(tmp_path / "none")) == {}
    fw = tmp_path / "fw"
    (fw / "flasher").mkdir(parents=True)
    assert ct.read_target(str(fw)) == (None, None)
    (fw / "FIRMWARE_VERSION").write_text("3\n")
    (fw / "tally-firmware.bin").write_bytes(b"x")
    assert ct.read_target(str(fw)) == (None, None)  # no esptool: nothing to flash with
    (fw / "flasher/esptool.py").write_text("")
    assert ct.read_target(str(fw)) == (3, str(fw / "tally-firmware.bin"))


def test_the_journal_never_gets_the_wifi_name():
    assert ct.light_log_line("WIFI-SET ok ssid=venue") == "WIFI-SET ok"
    assert ct.light_log_line("VERSION 3 wifi=set id=4 src=usb ota=set").startswith("VERSION 3")
    assert ct.light_log_line("ID-SET refused (want SET-ID <1..99>)").startswith("ID-SET")
    assert ct.light_log_line("[link] wifi=up rssi=-50") is None


def test_flash_runs_the_artifacts_esptool_with_the_pinned_shape(tmp_path):
    fw = tmp_path / "fw"
    (fw / "flasher").mkdir(parents=True)
    log = tmp_path / "argv"
    (fw / "flasher/esptool.py").write_text(
        "import sys\nopen(%r, 'w').write(' '.join(sys.argv[1:]))\nprint('Hash of data verified.')\n" % str(log))
    ok, detail = ct.flash(str(fw), "/x/tally-firmware.bin", "/dev/ttyUSB7")
    assert ok and "Hash of data verified." in detail
    assert log.read_text() == ("--chip esp8266 --port /dev/ttyUSB7 --baud 230400 --before default_reset "
                               "--after hard_reset write_flash 0x0 /x/tally-firmware.bin")
    (fw / "flasher/esptool.py").write_text("import sys\nprint('A fatal error occurred')\nsys.exit(2)\n")
    ok, detail = ct.flash(str(fw), "b", "d")
    assert not ok and "rc=2" in detail


def _gray_relay(one_write=False):
    """A one-client WebSocket relay that answers the upgrade and sends TALLY-PVW 0 + TALLY-PGM 0;
    one_write=True sends the 101 and both frames in ONE write, so they arrive with the handshake."""
    import socket
    import threading
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = c.recv(1024)
                if not chunk:
                    break
                buf += chunk
            head = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
            frames = b"".join(bytes([0x81, len(t)]) + t for t in (b"TALLY-PVW 0", b"TALLY-PGM 0"))
            if one_write:
                c.sendall(head + frames)
            else:
                c.sendall(head)
                c.sendall(frames)
    threading.Thread(target=serve, daemon=True).start()
    return srv


@pytest.mark.parametrize("one_write", [False, True])
def test_the_service_flashes_a_silent_light_on_a_pty_end_to_end(tmp_path, one_write):
    """The real run loop against a pty light that never answers, the relay saying gray: one
    UPDATING line, one esptool run, then the reopened light is asked VERSION? again.
    one_write (8.12.2026): TALLY frames that arrive in the same read as the 101 sat in the relay
    buffer unparsed until the next relay byte, so the flash waited for gray forever."""
    relay = _gray_relay(one_write)
    fw = tmp_path / "fw"
    (fw / "flasher").mkdir(parents=True)
    (fw / "FIRMWARE_VERSION").write_text("3\n")
    (fw / "tally-firmware.bin").write_bytes(b"x")
    log = tmp_path / "flashed"
    (fw / "flasher/esptool.py").write_text(
        "import sys\nopen(%r, 'a').write(sys.argv[sys.argv.index('--port') + 1] + '\\n')\n" % str(log))
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    drv = tmp_path / "drv.py"
    drv.write_text(
        "import sys\nsys.path.insert(0, %r)\nimport importlib.util\n"
        "spec = importlib.util.spec_from_file_location('ct', %r)\nct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\nct.VERSION_WAIT_S = 1.0\nct.VERSION_ASK_EVERY_S = 0.3\n"
        "sys.argv = ['ct', '--api-port', '0', '--machine-file', '', '--name', 'cam4-usb', '--host', '127.0.0.1', '--port', '%d', '--device', %r,"
        " '--id', '4', '--firmware-dir', %r]\nct.main()\n"
        % (str(SCRIPT.parent), str(SCRIPT), relay.getsockname()[1], dev, str(fw)))
    p = subprocess.Popen([sys.executable, str(drv)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    got = b""
    try:
        import select
        import time
        end = time.time() + 12
        while time.time() < end and not (log.exists() and got.count(b"VERSION?") >= 4):
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                got += os.read(master, 4096)
    finally:
        p.kill()
        out = p.communicate()[0]
        os.close(master)
        os.close(slave)
        relay.close()
    assert log.read_text().splitlines() == [dev], out
    assert b"UPDATING\n" in got
    assert got.index(b"VERSION?") < got.index(b"UPDATING") < got.rindex(b"VERSION?")
    assert "FLASH %s: recovery" % dev in out and "FLASH %s done" % dev in out


def test_without_the_relay_a_silent_light_is_never_flashed_on_a_pty(tmp_path):
    """Review 8.12.2026: no relay = the tally state is unknown, so not even a recovery flash starts."""
    fw = tmp_path / "fw"
    (fw / "flasher").mkdir(parents=True)
    (fw / "FIRMWARE_VERSION").write_text("3\n")
    (fw / "tally-firmware.bin").write_bytes(b"x")
    log = tmp_path / "flashed"
    (fw / "flasher/esptool.py").write_text("open(%r, 'a').write('x')\n" % str(log))
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    drv = tmp_path / "drv.py"
    drv.write_text(
        "import sys\nsys.path.insert(0, %r)\nimport importlib.util\n"
        "spec = importlib.util.spec_from_file_location('ct', %r)\nct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\nct.VERSION_WAIT_S = 0.5\nct.VERSION_ASK_EVERY_S = 0.2\n"
        "sys.argv = ['ct', '--api-port', '0', '--machine-file', '', '--name', 'cam4-usb', '--host', '192.0.2.1', '--port', '9', '--device', %r,"
        " '--id', '4', '--firmware-dir', %r]\nct.main()\n" % (str(SCRIPT.parent), str(SCRIPT), dev, str(fw)))
    p = subprocess.Popen([sys.executable, str(drv)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        import select
        import time
        end = time.time() + 5
        while time.time() < end:
            r, _, _ = select.select([master], [], [], 0.2)
            if r:
                os.read(master, 4096)
    finally:
        p.kill()
        out = p.communicate()[0]
        os.close(master)
        os.close(slave)
    assert not log.exists(), out
    assert "tally state is unknown" in out, out

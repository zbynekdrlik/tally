"""issue 1595 (owner 13.12.2026: the rig WiFi gets a new password): a tally light reports a short
fingerprint of the WiFi it stores (`wififp=` in VERSION), and its cambox sends SET-WIFI whenever that
fingerprint is not the one of its own credential, not only on `wifi=none`.

The fingerprint is the first 8 hex digits of SHA-256 over the raw bytes `ssid TAB password`. The light
computes it with tally/esp/WsTally/tally_wifi_fp.h (pure C), the cambox with
scripts/cambox_tally.py wifi_fingerprint. This file compiles the header on the host (as C and as C++,
the way the Arduino build reads it) and pins both against Python's hashlib and one literal vector.
"""
import hashlib
import importlib.util
import os
import pty
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
HEADER = REPO / "tally/esp/WsTally/tally_wifi_fp.h"
INO = REPO / "tally/esp/WsTally/WsTally.ino"
BUILD = REPO / "tally/esp/build-firmware.sh"
SCRIPT = REPO / "scripts" / "cambox_tally.py"
spec = importlib.util.spec_from_file_location("cambox_tally_1595", SCRIPT)
ct = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ct)

# The cross-language vector: low-entropy words, never a real WiFi. Computed once with hashlib
# (sha256(b"rig-wifi\tcorrect horse battery").hexdigest()[:8]) and pinned here, so a change of the
# input encoding, the separator or the truncation on EITHER side breaks this test.
PINNED_SSID = "rig-wifi"
PINNED_PASS = "correct horse battery"
PINNED_FP = "ec95ba82"


def _fp(ssid, password):
    """The fingerprint as the design defines it, independent of both implementations under test."""
    return hashlib.sha256(ssid.encode("utf-8") + b"\t" + password.encode("utf-8")).hexdigest()[:8]


DRIVER = r'''
#include <stdio.h>
#include <string.h>
#include "tally_wifi_fp.h"
int main(int argc, char **argv) {
  if (argc == 4 && strcmp(argv[1], "fp") == 0) {        /* fp <ssid> <password>: the VERSION field */
    char fp[9];
    tally_wifi_fp(argv[2], argv[3], fp);
    printf("%s\n", fp);
  } else if (argc == 3 && strcmp(argv[1], "sha") == 0) {  /* sha <text>: the whole SHA-256, hex */
    tally_sha256_ctx c;
    uint8_t d[32];
    int i;
    tally_sha256_init(&c);
    tally_sha256_update(&c, (const uint8_t *)argv[2], strlen(argv[2]));
    tally_sha256_final(&c, d);
    for (i = 0; i < 32; i++) printf("%02x", d[i]);
    printf("\n");
  } else {
    return 2;
  }
  return 0;
}
'''


@pytest.fixture(scope="module", params=["cc", "c++"])
def prog(request, tmp_path_factory):
    """The driver built from the header. A missing compiler FAILS (CI's ubuntu runner has both)."""
    compiler = shutil.which(request.param)
    assert compiler, f"no {request.param} on PATH: the WiFi fingerprint header cannot be checked"
    d = tmp_path_factory.mktemp(request.param.replace("+", "p"))
    src = d / ("drv.c" if request.param == "cc" else "drv.cpp")
    src.write_text(DRIVER)
    exe = d / "drv"
    std = ["-std=c99"] if request.param == "cc" else ["-std=c++17"]
    r = subprocess.run([compiler, *std, "-Wall", "-Wextra", "-Werror", "-I", str(HEADER.parent), str(src),
                        "-o", str(exe)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr

    def run(*args):
        return subprocess.run([str(exe), *args], capture_output=True, text=True, check=True).stdout.strip()
    return run


# ---- the fingerprint: C == Python == the definition -----------------------------------------------


def test_the_pinned_vector_is_the_definition():
    assert _fp(PINNED_SSID, PINNED_PASS) == PINNED_FP


def test_the_c_header_gives_the_pinned_vector(prog):
    assert prog("fp", PINNED_SSID, PINNED_PASS) == PINNED_FP


def test_the_cambox_gives_the_pinned_vector():
    assert ct.wifi_fingerprint(PINNED_SSID, PINNED_PASS) == PINNED_FP


@pytest.mark.parametrize("n", [0, 1, 54, 55, 56, 57, 63, 64, 65, 119, 120, 127, 128, 129, 200])
def test_the_c_sha256_matches_hashlib_on_every_block_boundary(prog, n):
    """55/56 and 119/120 are where the length no longer fits the last block (one more block of padding)."""
    text = "".join(chr(0x21 + (i * 7) % 90) for i in range(n))
    assert prog("sha", text) == hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize("ssid,password", [
    ("newlevel.media", "plain words here"),
    ("SNV rig", ""),                         # an open-style empty password still has a fingerprint
    ("x", "y" * 64),                         # the firmware's longest password
    ("s" * 32, "a b\"c$d\\e'f"),             # the longest SSID, shell-awkward password bytes
    ("kostol-ž", "heslo-čšť"),               # UTF-8 bytes are hashed raw, as the light stores them
])
def test_c_and_python_agree_with_the_definition(prog, ssid, password):
    want = _fp(ssid, password)
    assert prog("fp", ssid, password) == want
    assert ct.wifi_fingerprint(ssid, password) == want


def test_another_password_or_ssid_gives_another_fingerprint(prog):
    base = prog("fp", "rig", "old words")
    assert prog("fp", "rig", "new words") != base
    assert prog("fp", "rig2", "old words") != base
    # the separator is part of the input: moving a character across it changes the fingerprint
    assert prog("fp", "ab", "c") != prog("fp", "a", "bc")


# ---- the firmware reports it ----------------------------------------------------------------------


def _code():
    return "\n".join(line.split("//", 1)[0] for line in INO.read_text().splitlines())


def _fn(s, sig):
    start = s.index(sig)
    while s.index(";", start) < s.index("{", start):  # skip a forward declaration
        start = s.index(sig, start + 1)
    depth = 0
    for i in range(s.index("{", start), len(s)):
        depth += {"{": 1, "}": -1}.get(s[i], 0)
        if depth == 0:
            return s[start:i + 1]
    raise AssertionError(sig)


def test_version_reports_the_fingerprint_of_the_wifi_in_use_never_the_password():
    s = _code()
    assert '#include "tally_wifi_fp.h"' in s
    rv = _fn(s, "void reportVersion(")
    assert '"VERSION %d wifi=%s wififp=%s nets=%d id=%d src=%s ota=%s board=%s letter=%c\\n"' in rv
    # tally#9 (v16): the FRONT network (what a cambox sent last), whichever stored one the light joined
    assert "tally_wifi_fp(nets[0].ssid, nets[0].pass, fp)" in rv
    assert rv.index("if (nets_n > 0)") < rv.index("tally_wifi_fp(")   # none stored: '-'
    assert 'char fp[9] = "-";' in rv
    # the printf arguments never carry the password itself
    args = rv[rv.index("USE_SERIAL.printf("):]
    assert "wifi_pass" not in args and ".pass" not in args


def test_set_wifi_never_turns_a_radio_the_cambox_switched_off_back_on():
    """A light a cambox drives has its radio off (issue 1587). SET-WIFI (now sent whenever the light
    holds another WiFi) must only store it; wifiStation() joins it when USB goes silent."""
    sw = _fn(_code(), "void setWifi(")
    begin = sw.index("WiFi.begin(wifi_ssid, wifi_pass);")
    guard = sw.index("if (!wifi_off) {")
    assert guard < sw.index("WiFi.disconnect();") < begin
    assert sw.index("saveWifi();") < guard   # stored first, whatever the radio does
    station = _fn(_code(), "void wifiStation(")
    assert "if (wifi_ssid[0]) WiFi.begin(wifi_ssid, wifi_pass);" in station


def test_the_firmware_version_is_at_least_11_and_the_build_ships_the_header():
    s = _code()
    assert int(re.search(r"#define FW_VERSION (\d+)", s).group(1)) >= 11   # v12: tally#1 / tally#2
    assert (REPO / "tally/esp/FIRMWARE_VERSION").read_text().strip() == re.search(r"#define FW_VERSION (\d+)", s).group(1)
    cp = [line for line in BUILD.read_text().splitlines() if line.startswith("cp ") and "tally_matrix.h" in line]
    assert len(cp) == 1 and '"$here/WsTally/tally_wifi_fp.h"' in cp[0] and "secrets.h" not in cp[0], cp


def test_the_header_is_pure_c_and_names_the_definition():
    h = HEADER.read_text()
    assert "Arduino.h" not in h and "#include <stdint.h>" in h
    assert "SHA-256" in h and "TAB" in h and "8" in h


# ---- the cambox: parse it, act on it, never log it ------------------------------------------------

CONF = {"SSID": "rig-new", "PASSWORD": "new words here", "OTA": "ota-words"}
OLD_FP = _fp("rig-old", "old words here")
NEW_FP = _fp("rig-new", "new words here")


def _v(fp, fw=11, wifi="set"):
    return ("VERSION %d wifi=%s wififp=%s id=4 src=usb ota=set board=esp8266 letter=A" % (fw, wifi, fp))


def test_parse_version_reads_the_fingerprint():
    assert ct.parse_version(_v(OLD_FP))["wififp"] == OLD_FP
    assert ct.parse_version(_v("-", wifi="none"))["wififp"] is None
    assert ct.parse_version("VERSION 10 wifi=set id=4 src=usb ota=set board=esp8266 letter=A")["wififp"] is None
    for junk in ("1234567", "123456789", "ABCDEF12", "zzzzzzzz", ""):
        assert ct.parse_version(_v(junk))["wififp"] is None, junk


def _keeper(conf=None):
    k = ct.Keeper(4, 11, CONF if conf is None else conf)
    k.reset(0.0)
    return k


def test_a_light_on_another_wifi_gets_set_wifi_and_then_is_asked_again():
    k = _keeper()
    k.on_version(ct.parse_version(_v(OLD_FP)))
    assert k.lines(1.0) == [b"SET-WIFI rig-new\tnew words here\n", b"SET-OTA ota-words\n"]
    assert k.lines(1.5) == [b"VERSION?\n"]                   # what it stored decides the next line
    k.on_version(ct.parse_version(_v(NEW_FP)))
    assert k.lines(2.0) == [b"SET-ID 4\n"]
    assert all(not line.startswith(b"SET-WIFI") for t in range(3, 400) for line in k.lines(float(t)))


def test_the_same_ssid_with_a_new_password_reads_as_another_wifi():
    """Owner fact 13.12.2026 (relayed): the new rig WiFi keeps its SSID, only the password changes. The
    fingerprint covers the password, so a light still on the old password is moved."""
    conf = {"SSID": "rig", "PASSWORD": "new words here"}
    k = _keeper(conf=conf)
    k.on_version(ct.parse_version(_v(_fp("rig", "old words here"))))
    assert k.wifi_state() == "another WiFi than the credential's"
    assert k.lines(1.0) == [b"SET-WIFI rig\tnew words here\n"]
    k.on_version(ct.parse_version(_v(_fp("rig", "new words here"))))
    assert k.wifi_state() == "the credential's WiFi"
    assert ct.wifi_fingerprint("rig", "old words here") != ct.wifi_fingerprint("rig", "new words here")


def test_a_light_on_the_credentials_wifi_gets_no_set_wifi():
    k = _keeper()
    k.on_version(ct.parse_version(_v(NEW_FP)))
    sent = [line for t in range(1, 400) for line in k.lines(float(t))]
    assert not any(line.startswith(b"SET-WIFI") for line in sent), sent


def test_a_light_without_a_fingerprint_keeps_the_old_behaviour():
    """v3..v10 report only wifi=set|none: SET-WIFI on none, never on set (an unknown WiFi is left alone)."""
    k = _keeper()
    k.on_version(ct.parse_version("VERSION 10 wifi=set id=4 src=usb ota=set board=esp8266 letter=A"))
    assert not any(line.startswith(b"SET-WIFI") for t in range(1, 400) for line in k.lines(float(t)))
    k2 = _keeper()
    k2.on_version(ct.parse_version("VERSION 10 wifi=none id=4 src=usb ota=set board=esp8266 letter=A"))
    assert k2.lines(1.0)[0] == b"SET-WIFI rig-new\tnew words here\n"


def test_a_light_that_keeps_its_old_wifi_is_retried_at_most_once_a_minute():
    k = _keeper()
    sent = []
    for t in range(0, 301):
        sent += k.lines(float(t))
        if k.info is None and k.asked_at is not None:
            k.on_version(ct.parse_version(_v(OLD_FP)))   # it never takes the new one (a refused line)
    n = sent.count(b"SET-WIFI rig-new\tnew words here\n")
    assert 1 <= n <= 6, sent                               # 300 s / SET_SECRET_EVERY_S
    assert ct.SET_SECRET_EVERY_S == 60.0
    assert k.flash_reason(300.0, "d") is None              # re-asking never turns into a recovery flash


def test_no_credential_means_no_set_wifi_whatever_the_light_holds():
    k = _keeper(conf={})
    k.on_version(ct.parse_version(_v(OLD_FP)))
    assert not any(line.startswith(b"SET-WIFI") for line in k.lines(1.0))


def test_the_wifi_state_names_what_the_light_holds_against_the_credential():
    k = _keeper()
    assert k.wifi_state() is None                          # no VERSION yet
    k.on_version(ct.parse_version(_v(NEW_FP)))
    assert k.wifi_state() == "the credential's WiFi"
    k.on_version(ct.parse_version(_v(OLD_FP)))
    assert k.wifi_state() == "another WiFi than the credential's"
    k.on_version(ct.parse_version(_v("-", wifi="none")))
    assert k.wifi_state() == "no WiFi"
    k.on_version(ct.parse_version("VERSION 10 wifi=set id=4 src=usb ota=set board=esp8266 letter=A"))
    assert k.wifi_state() == "a WiFi it cannot fingerprint (firmware v10)"
    assert _keeper(conf={}).wifi_state() is None


def test_the_journal_never_gets_the_fingerprint():
    """The fingerprint is a fast 32-bit check of the password: it stays between the light and its cambox."""
    line = ct.light_log_line(_v(OLD_FP))
    assert line.startswith("VERSION 11 wifi=set") and OLD_FP not in line and "wififp=(hidden)" in line
    assert ct.light_log_line(_v("-", wifi="none")).startswith("VERSION 11 wifi=none")


def test_the_service_moves_a_light_to_the_credentials_wifi_on_a_pty(tmp_path):
    """The real run loop against a pty light that holds another WiFi (no relay, a current firmware): it
    gets the credential's SET-WIFI once, is asked again, and the journal names the change without the
    password, the SSID's password or either fingerprint."""
    conf = tmp_path / "tally-wifi"
    conf.write_text("SSID=rig-new\nPASSWORD=new words here\n")
    fw = tmp_path / "fw"
    (fw / "flasher").mkdir(parents=True)
    (fw / "FIRMWARE_VERSION").write_text("11\n")
    (fw / "tally-firmware.bin").write_bytes(b"x")
    (fw / "flasher/esptool.py").write_text("raise SystemExit(9)\n")
    # a relay port nothing listens on: refused at once, so the loop never waits on a connect timeout
    import socket
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()
    master, slave = pty.openpty()
    dev = os.ttyname(slave)
    drv = tmp_path / "drv.py"
    drv.write_text(
        "import sys\nimport importlib.util\n"
        "spec = importlib.util.spec_from_file_location('ct', %r)\nct = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(ct)\nct.VERSION_ASK_EVERY_S = 0.2\n"
        "sys.argv = ['ct', '--api-port', '0', '--machine-file', '', '--name', 'cam4-usb', '--host', '127.0.0.1', '--port', '%d', '--device', %r,"
        " '--id', '4', '--firmware-dir', %r, '--conf', %r]\nct.main()\n"
        % (str(SCRIPT), port, dev, str(fw), str(conf)))
    p = subprocess.Popen([sys.executable, str(drv)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    got = b""
    holds = OLD_FP
    answered = 0
    try:
        import select
        import time
        end = time.time() + 10
        while time.time() < end:
            if answered >= 2:
                end = min(end, time.time() + 2.0)   # let the service log the light's new WiFi
            r, _, _ = select.select([master], [], [], 0.2)
            if not r:
                continue
            got += os.read(master, 4096)
            while b"\n" in got:
                line, got = got.split(b"\n", 1)
                if line == b"VERSION?":
                    os.write(master, (_v(holds) + "\n").encode())
                    if holds == NEW_FP:
                        answered += 1
                elif line.startswith(b"SET-WIFI "):
                    assert line == b"SET-WIFI rig-new\tnew words here", line
                    holds = NEW_FP
                    answered += 1
    finally:
        p.kill()
        out = p.communicate()[0]
        os.close(master)
        os.close(slave)
    assert answered >= 2, out
    assert "light WiFi: another WiFi than the credential's" in out, out
    assert "light WiFi: the credential's WiFi" in out, out
    assert "-> light SET-WIFI (from the credential, not logged)" in out, out
    for secret in ("new words here", OLD_FP, NEW_FP):
        assert secret not in out, secret

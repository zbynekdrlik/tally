"""issue 1578 v3: SET-ID over USB, the JOIN fields, OTA with an EEPROM password, the update signal."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
INO = REPO / "tally/esp/WsTally/WsTally.ino"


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


def test_fw_version_matches_the_version_file():
    s = _code()
    v = (REPO / "tally/esp/FIRMWARE_VERSION").read_text().strip()
    # issue 1587: v4 = the two-board sketch (board= in VERSION / JOIN, the ESP32-S3's stored id); v5 = the
    # light's letter, the letter + number on WiFi, WiFi off on a cambox (owner 11.12.2026)
    # v6: the letter + number blink only for the first 10 s (owner 11.12.2026)
    # v7: the S3 runs cooler (LED cap, 80 MHz, a yielding loop)
    # v8: the CPU stays at 240 MHz (80 MHz corrupted the LED stream with the WiFi on)
    # v9: a reset from the USB host restarts once, so the LEDs start clean
    # v10: a visible idle dot on the matrix
    # v11 (issue 1595): VERSION carries wififp=, the fingerprint of the stored WiFi
    # v12 (tally#1, tally#2): LINK to the relay, roaming to a stronger AP, the S3 heat guard
    # v13 (tally#2): the ESP32-C3 ring light; v14: its button sets the number and the brightness
    # v15 (tally#2): the C3's onboard LED dark, the heartbeat, the button's dots + fill + yellow preview
    # v16 (tally#9): several stored WiFi networks, a failed join falls back to another one
    assert re.search(r"#define FW_VERSION (\d+)", s).group(1) == v == "18"


def test_v2_eeprom_layout_is_kept_and_ota_extends_after_byte_99():
    s = _code()
    assert "#define EE_LUMI 0" in s and "#define EE_WIFI_MAGIC 1" in s
    assert "#define EE_SSID 2" in s and "#define EE_PASS 35" in s
    assert "#define EE_OTA_MAGIC 100" in s and "#define EE_OTA 101" in s
    assert "#define EE_OTA_MAX 64" in s
    # issue 1587: the ESP32-S3's stored id after the v3 bytes, so no older byte moves
    assert "#define EE_ID_MAGIC 166" in s and "#define EE_ID 167" in s
    # v5 (issue 1587): the light's letter after the id, again no older byte moves
    assert "#define EE_LETTER_MAGIC 168" in s and "#define EE_LETTER 169" in s
    # tally#9 (v16): WiFi slots 1 and 2 after the letter, 99 bytes each: 170 + 2 * 99
    assert "#define EEPROM_SIZE TALLY_NET_EE_END" in s
    assert "static_assert(TALLY_NET_EE_MORE == EE_LETTER + 1" in s


def test_set_id_is_usb_only_and_ram_only():
    s = _code()
    set_id = _fn(s, "void setId(")
    assert "EEPROM" not in set_id
    assert "n < 1 || n > 99" in set_id and "applyId(n, true);" in set_id
    apply = _fn(s, "void applyId(")   # v5: shared with SET-ID-OF (WiFi, by letter)
    assert "EEPROM" not in apply
    assert "WiFi.hostname(hostname)" in apply and "startBlink()" in apply
    assert "joinText()" in apply and "reportVersion()" in apply
    # only the USB reader dispatches SET-ID / SET-OTA / UPDATING, never the WebSocket parser
    parse = _fn(s, "void parseMessage(")
    # v5 (owner 11.12.2026): the one exception is SET-ID-OF <letter> <n>, re-assigning a light by its letter
    for word in ("SET-ID ", "SET-OTA", "UPDATING", "SET-WIFI", "SET-LETTER"):
        assert word not in parse
    usb = _fn(s, "void readUsb(")
    assert 'strncmp(usb_line, "SET-ID ", 7) == 0' in usb
    assert 'strncmp(usb_line, "SET-OTA ", 8) == 0' in usb


def test_version_line_and_join_carry_id_source_and_version():
    s = _code()
    # issue 1587: both also name the board, last, so the v3 fields keep their place
    # v5: then the light's letter; v11 (issue 1595): wififp= right after wifi=
    assert '"VERSION %d wifi=%s wififp=%s nets=%d id=%d src=%s ota=%s board=%s letter=%c\\n"' in s
    join = _fn(s, "String joinText(")
    assert '"JOIN " + hostname + " id=" + String(tally_id) + " src=" + idSource() + " fw=" + String(FW_VERSION)' in join
    assert '" board=" + BOARD_NAME' in join
    src = _fn(s, "const char *idSource(")
    assert 'if (id_from_usb) return "usb";' in src and 'return "dip";' in src


def test_ota_runs_only_with_a_stored_password():
    s = _code()
    start = _fn(s, "void startOta(")
    assert "if (ota_started || !ota_pass[0]) return;" in start
    assert start.index("setPassword(ota_pass)") < start.index("ArduinoOTA.begin(false)")
    assert start.index("setHostname(") < start.index("ArduinoOTA.begin(false)")
    load = _fn(s, "void loadOta(")
    assert "OTA_MAGIC" in load
    set_ota = _fn(s, "void setOta(")
    assert "pl == 0 || pl > EE_OTA_MAX" in set_ota and "EEPROM.commit()" in set_ota
    assert set_ota.index("strcmp(arg, ota_pass) == 0") < set_ota.index("EEPROM.write")  # no wear when unchanged
    loop = _fn(s, "void loop(")
    assert "startOta();" in loop and "if (ota_started) ArduinoOTA.handle();" in loop


def test_the_passwords_are_never_logged():
    s = _code()
    assert "[usb] SET-OTA (password not logged)" in s
    for fn in ("void setOta(", "void setWifi("):
        body = _fn(s, fn)
        assert "%s" not in body or "arg" not in body.split("printf", 1)[-1].split(";", 1)[0]


def test_updating_shows_violet_and_freezes_the_ring():
    s = _code()
    usb = _fn(s, "void readUsb(")
    i = usb.index('strcmp(usb_line, "UPDATING") == 0')
    assert "updating = true;" in usb[i:i + 300] and "doSignal(violet);" in usb[i:i + 300]
    loop = _fn(s, "void loop(")
    assert "UPDATING_MAX_MS" in loop  # a flash that never came does not leave the light violet
    assert loop.index("if (updating) return;") < loop.index("blink_steps > 0")
    start = _fn(s, "void startOta(")
    assert "onStart" in start and "doSignal(violet)" in start and "onProgress" in start


def test_the_id_blink_never_blocks_the_loop():
    s = _code()
    setup = _fn(s, "void setup(")
    assert "startBlink();" in setup
    assert not re.search(r"for \(int i = 0; i < tally_id;", setup)
    loop = _fn(s, "void loop(")
    assert "blink_steps--" in loop


def test_set_wifi_skips_an_unchanged_value_and_reports_its_version():
    """Review 8.12.2026: a repeated SET-WIFI must cost no EEPROM write and no reconnect, and the
    light says what it stored at once (the cambox re-asks VERSION after every SET-WIFI)."""
    src = (REPO / "tally/esp/WsTally/WsTally.ino").read_text()
    body = src[src.index("void setWifi(const char *arg) {"):]
    body = body[:body.index("\n}\n")]
    unchanged = body.index("WIFI-SET ok (unchanged)")
    assert unchanged < body.index("saveWifi();") < body.index("WiFi.begin(")   # tally#9: one commit, all slots
    save = src[src.index("void saveWifi() {"):]
    assert "EEPROM.commit();" in save[:save.index("\n}\n")]
    assert body.count("reportVersion();") == 2

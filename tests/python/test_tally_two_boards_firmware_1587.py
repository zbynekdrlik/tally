"""issue 1587 (owner 10.12.2026): one tally sketch for the old ESP8266 ring lights AND the new ESP32-S3
8x8 matrix lights, and a build that ships both image sets plus both flashers."""
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
INO = REPO / "tally/esp/WsTally/WsTally.ino"
BUILD = REPO / "tally/esp/build-firmware.sh"
LIB = REPO / "scripts/lib/tally-firmware.sh"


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


def _board_blocks():
    """(esp8266 block, esp32s3 block) of the per-board constants."""
    s = INO.read_text()
    start = s.index("#if defined(ESP8266)\n// The old lights")
    mid = s.index("#else", start)
    end = s.index("#endif", mid)
    return s[start:mid], s[mid:end]


# ---- the sketch ----------------------------------------------------------------------------------


def test_the_sketch_builds_for_exactly_the_two_boards():
    s = _code()
    assert "#if defined(ESP8266)\n#include <ESP8266WiFi.h>\n#include <Hash.h>" in s
    assert "#elif defined(CONFIG_IDF_TARGET_ESP32S3)\n#include <WiFi.h>" in s
    assert "#error" in s and '#include "tally_matrix.h"' in s


def test_the_per_board_constants():
    old, new = _board_blocks()
    for line in ('#define BOARD_NAME "esp8266"', "#define LED_PIN 0 ", "#define NUMPIXELS 7 ",
                 "#define LED_TYPE (NEO_GRB + NEO_KHZ800)", "#define HAS_DIP 1", "#define LED_MATRIX 0",
                 "#define BRIGHTNESS_CAP 255"):
        assert line in old, line
    # the owner's read of the first delivered board (11.12.2026): with NEO_GRB red and green were
    # swapped, so the S3 matrix's WS2812 take RGB order
    for line in ('#define BOARD_NAME "esp32s3"', "#define LED_PIN 14", "#define NUMPIXELS 64",
                 "#define LED_TYPE (NEO_RGB + NEO_KHZ800)", "#define MATRIX_ROTATION 0", "#define HAS_DIP 0",
                 "#define LED_MATRIX 1"):
        assert line in new, line
    # Waveshare: "the LED brightness should not be set too high"; its demos use 40..60 of 255
    cap = int(re.search(r"#define BRIGHTNESS_CAP (\d+)", new).group(1))
    assert 0 < cap <= 60
    # the source of the pin / count / colour order is named where the constants are
    assert "https://files.waveshare.com/wiki/ESP32-S3-Matrix/ESP32-S3-Matrix-Demo.zip" in new
    assert "https://www.waveshare.com/wiki/ESP32-S3-Matrix" in new


def test_version_and_join_name_the_board():
    s = _code()
    rv = _fn(s, "void reportVersion(")
    # v5 (issue 1587, owner 11.12.2026): the light's letter follows the board, last
    assert "board=%s letter=%c\\n" in rv and "BOARD_NAME" in rv
    assert '" board=" + BOARD_NAME' in _fn(s, "String joinText(")


def test_the_id_source_on_each_board():
    src = _fn(_code(), "const char *idSource(")
    assert src.index('if (id_from_usb) return "usb";') < src.index("#if HAS_DIP")
    assert 'return "dip";' in src and 'return id_from_store ? "nvs" : "none";' in src


def test_the_s3_stores_its_set_id_and_reads_it_back_at_power_on():
    s = _code()
    save = _fn(s, "void saveId(")
    dip, nodip = save.split("#else", 1)
    assert "EEPROM" not in dip                       # the ESP8266 keeps SET-ID in RAM (its DIP switches rule)
    assert nodip.index("EEPROM.read(EE_ID) == n) return;") < nodip.index("EEPROM.write(EE_ID")  # no wear
    assert "EEPROM.commit();" in nodip
    # v5: SET-ID (USB) and SET-ID-OF (WiFi, by letter) share applyId
    apply = _fn(s, "void applyId(")
    assert apply.index("tally_id = n;") < apply.index("saveId(n);") < apply.index("startBlink();")
    setup = _fn(s, "void setup(")
    stored = setup[setup.index("#else", setup.index("#if HAS_DIP")):]
    assert "EEPROM.read(EE_ID_MAGIC) == ID_MAGIC" in stored and "<= 99" in stored and "id_from_store = true;" in stored
    assert setup.index("EEPROM.begin(EEPROM_SIZE);") < setup.index("EEPROM.read(EE_ID_MAGIC)")


def test_an_unassigned_light_is_never_red_or_green():
    """Today a DIP-0 light turns red whenever pgm = 0; a new ESP32-S3 has id 0 until a cambox assigns."""
    parse = _fn(_code(), "void parseMessage(")
    assert "tally_id != 0 && pgm == tally_id" in parse and "tally_id != 0 && pvw == tally_id" in parse
    assert "tally_id != 0 && (pgm == tally_id || pvw == tally_id || trs == tally_id)" in parse


def test_the_matrix_shows_the_number_then_the_state():
    s = _code()
    # v6 (owner 11.12.2026): the matrix shows the letter + number (drawIdentity) for IDENT_SHOW_MS, the
    # ring keeps its red blinks
    blink = _fn(s, "void startBlink(")
    assert "blink_steps = 1;" in blink and "blink_steps = tally_id * 2;" in blink
    loop = _fn(s, "void loop(")
    i = loop.index("if (blink_steps > 0)")
    assert "drawIdentity(currentMillis" in loop[i:] and "IDENT_SHOW_MS" in blink
    assert "void drawNumber(" not in s   # the number alone is no longer drawn
    cells = _fn(s, "void drawCells(")   # v5: every matrix picture (number, letter) draws through it
    assert "tally_matrix_index(x, y, MATRIX_ROTATION)" in cells and "cappedBrightness(luminance)" in cells


def test_every_draw_is_capped_for_the_usb_power_budget():
    s = _code()
    assert "setBrightness(luminance)" not in s       # SET-LUMINANCE never reaches the LEDs uncapped
    assert re.findall(r"setBrightness\((.*?)\);", s) == ["cappedBrightness(luminance)"] * 2
    cap = _fn(s, "uint8_t cappedBrightness(")
    assert "(lumi * BRIGHTNESS_CAP) / 255" in cap


def test_the_ring_shapes_map_to_the_matrix():
    s = _code()
    region = _fn(s, "bool inRegion(")
    assert "tally_matrix_is_centre(i)" in region and "(i == 0)" in region
    loop = _fn(s, "void loop(")
    assert "doSignal(tally_color, R_DOT);" in loop and "doSignal(tally_color, R_RING);" in loop


def test_the_s3_ota_listens_where_the_esp8266_does():
    start = _fn(_code(), "void startOta(")
    s3 = start[start.index("#else"):]
    assert s3.index("ArduinoOTA.setPort(8266);") < s3.index("ArduinoOTA.begin();")
    assert s3.index("ArduinoOTA.setMdnsEnabled(false);") < s3.index("ArduinoOTA.begin();")


def test_the_s3_log_never_blocks_and_the_wifi_radio_stays_awake():
    setup = _fn(_code(), "void setup(")
    assert setup.index("USE_SERIAL.setTxTimeoutMs(0);") < setup.index("delay(500);")
    assert setup.index("base_hostname = espHostBase();") < setup.index("wifiStation();")
    station = _fn(_code(), "void wifiStation(")   # v5: setup and the WiFi-back-on path share it
    s3 = station[station.index("#else"):]
    assert s3.index("WiFi.hostname(hostname);") < s3.index("WiFi.mode(WIFI_STA);")  # the ESP32 takes it before
    assert "WiFi.setSleep(false);" in s3 and "WiFi.setAutoReconnect(true);" in s3


# ---- the build ------------------------------------------------------------------------------------


def test_the_build_compiles_both_fqbns_and_pins_the_s3_flasher():
    b = BUILD.read_text()
    assert 'FQBN="esp8266:esp8266:d1_mini"' in b and 'FQBN_S3="esp32:esp32:esp32s3:CDCOnBoot=cdc"' in b
    assert 'CORE_S3="esp32:esp32@3.3.13"' in b
    assert re.search(r'ESPTOOL_S3_SHA256="[0-9a-f]{64}"', b) and re.search(r'INTELHEX_SHA256="[0-9a-f]{64}"', b)
    assert '[ "$got" = "$sha" ] ||' in b
    assert b.index("set -euo pipefail") < b.index("\nhere=")


ACLI = r'''#!__PY__
import json, os, sys
a = sys.argv[1:]
if a[:3] == ["config", "get", "directories.data"]:
    print(os.environ["FAKE_DATA"]); sys.exit(0)
if a and a[0] == "compile":
    fqbn, out, sk = a[a.index("--fqbn") + 1], a[a.index("--output-dir") + 1], a[-1]
    with open(os.environ["FAKE_ACLI_LOG"], "a") as f:
        f.write(json.dumps({"fqbn": fqbn, "files": sorted(os.listdir(sk))}) + "\n")
    os.makedirs(out, exist_ok=True)
    tag = fqbn.split(":")[2].encode()
    open(os.path.join(out, "WsTally.ino.bin"), "wb").write(b"\xe9app-" + tag)
    if fqbn.startswith("esp32:"):
        open(os.path.join(out, "WsTally.ino.merged.bin"), "wb").write(b"\xe9merged-" + tag)
    sys.exit(0)
sys.exit("fake arduino-cli: unexpected %r" % a)
'''

CURL = r'''#!__PY__
import os, shutil, sys
a = sys.argv[1:]
shutil.copy(os.path.join(os.environ["FAKE_DL"], a[-1].rsplit("/", 1)[1]), a[a.index("-o") + 1])
'''

SHA = r'''#!__PY__
import hashlib, json, os, sys
pins = json.loads(os.environ["FAKE_PINS"])
p = sys.argv[1]
print(pins.get(os.path.basename(p)) or hashlib.sha256(open(p, "rb").read()).hexdigest(), " " + p)
'''


def _exe(path, text):
    path.write_text(text.replace("__PY__", sys.executable))
    path.chmod(0o755)


def _build_env(tmp_path, pinned):
    """A copy of tally/esp (+ a secrets.h that must never be built in), a fake arduino-cli + cores, a
    fake curl serving real-shaped downloads; pinned=True lets the fake downloads pass the sha256 pin."""
    esp = tmp_path / "esp"
    shutil.copytree(REPO / "tally/esp", esp, ignore=shutil.ignore_patterns("secrets.h"))
    (esp / "WsTally/secrets.h").write_text('#define WIFI_SSID "venue-tally"\n')
    data = tmp_path / "data"
    t8 = data / "packages/esp8266/hardware/esp8266/3.1.2/tools"
    for d in ("esptool/espressif", "esptool/flasher_stub", "esptool/test", "pyserial/serial"):
        (t8 / d).mkdir(parents=True)
    for f in ("esptool/esptool.py", "esptool/LICENSE", "pyserial/serial/__init__.py", "pyserial/LICENSE.txt",
              "espota.py", "esptool/test/big.bin"):
        (t8 / f).write_text("# " + f + "\n")
    t32 = data / "packages/esp32/hardware/esp32/3.3.13/tools"
    t32.mkdir(parents=True)
    (t32 / "espota.py").write_text("# the esp32 core's espota\n")
    dl = tmp_path / "dl"
    src = tmp_path / "esptool-4.14.0"
    (src / "esptool").mkdir(parents=True)
    (src / "esptool/__init__.py").write_text("# esptool 4.14\n")
    (src / "esptool.py").write_text("import esptool\n")
    (src / "LICENSE").write_text("GPLv2\n")
    dl.mkdir()
    with tarfile.open(dl / "esptool-4.14.0.tar.gz", "w:gz") as t:
        t.add(src, arcname="esptool-4.14.0")
    with zipfile.ZipFile(dl / "intelhex-2.3.0-py2.py3-none-any.whl", "w") as z:
        z.writestr("intelhex/__init__.py", "# intelhex\n")
        z.writestr("intelhex/test.py", "# tests, not shipped\n")
        z.writestr("intelhex-2.3.0.dist-info/LICENSE.txt", "BSD\n")
    fake = tmp_path / "fakebin"
    fake.mkdir()
    _exe(fake / "arduino-cli", ACLI)
    _exe(fake / "curl", CURL)
    b = BUILD.read_text()
    pins = {"esptool.tar.gz": re.search(r'ESPTOOL_S3_SHA256="([0-9a-f]+)"', b).group(1),
            "intelhex.whl": re.search(r'INTELHEX_SHA256="([0-9a-f]+)"', b).group(1)}
    if pinned:
        _exe(fake / "sha256sum", SHA)
    env = dict(os.environ, PATH=f"{fake}:{os.environ['PATH']}", ARDUINO_CLI=str(fake / "arduino-cli"),
               TALLY_SKIP_SETUP="1", FAKE_DATA=str(data), FAKE_DL=str(dl), FAKE_PINS=json.dumps(pins),
               FAKE_ACLI_LOG=str(tmp_path / "acli.log"), TMPDIR=str(tmp_path))
    return esp, env


def test_the_build_ships_both_image_sets_and_both_flashers(tmp_path):
    esp, env = _build_env(tmp_path, pinned=True)
    out = tmp_path / "out"
    r = subprocess.run(["bash", str(esp / "build-firmware.sh"), str(out)], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    builds = [json.loads(x) for x in (tmp_path / "acli.log").read_text().splitlines()]
    assert [b["fqbn"] for b in builds] == ["esp8266:esp8266:d1_mini", "esp32:esp32:esp32s3:CDCOnBoot=cdc"]
    # never secrets.h; issue 1595: + the WiFi fingerprint header
    assert all(b["files"] == ["WsTally.ino", "tally_matrix.h", "tally_wifi_fp.h"] for b in builds)
    assert (out / "tally-firmware.bin").read_bytes() == b"\xe9app-d1_mini"
    assert (out / "tally-firmware-esp32s3.bin").read_bytes() == b"\xe9merged-esp32s3"
    assert (out / "tally-firmware-esp32s3-ota.bin").read_bytes() == b"\xe9app-esp32s3"
    assert (out / "FIRMWARE_VERSION").read_text() == (REPO / "tally/esp/FIRMWARE_VERSION").read_text()
    s3 = out / "flasher/esp32s3"
    assert (s3 / "esptool/__init__.py").read_text() == "# esptool 4.14\n"
    assert (s3 / "esptool.py").is_file() and (s3 / "intelhex/__init__.py").is_file()
    assert not (s3 / "intelhex/test.py").exists()
    assert (s3 / "espota.py").read_text() == "# the esp32 core's espota\n"
    assert (s3 / "serial/__init__.py").is_file()
    assert {p.name for p in s3.glob("LICENSE.*")} == {"LICENSE.esptool", "LICENSE.intelhex", "LICENSE.pyserial"}
    assert not (out / "flasher/test").exists() and (out / "flasher/espota.py").read_text() == "# espota.py\n"
    # what the build ships is exactly what every installer accepts
    ok = subprocess.run(["bash", "-c", 'set -euo pipefail; . "$1"; tally_fw_src_ok "$2"', "h", str(LIB), str(out)],
                        capture_output=True, text=True)
    assert ok.returncode == 0, ok.stdout + ok.stderr


def test_the_build_refuses_a_download_that_is_not_the_pinned_one(tmp_path):
    esp, env = _build_env(tmp_path, pinned=False)
    r = subprocess.run(["bash", str(esp / "build-firmware.sh"), str(tmp_path / "out")], capture_output=True,
                       text=True, env=env)
    assert r.returncode != 0
    assert "esptool-4.14.0.tar.gz: sha256" in r.stderr and "!= pinned" in r.stderr
    assert not (tmp_path / "out/flasher/esp32s3/esptool").exists()


def test_the_lib_refuses_an_artifact_without_the_s3_images(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_tally_firmware_lib_1578 import _artifact
    for missing in ("tally-firmware-esp32s3.bin", "tally-firmware-esp32s3-ota.bin", "flasher/esp32s3/esptool.py",
                    "flasher/esp32s3/espota.py"):
        a = _artifact(tmp_path / missing.replace("/", "_"))
        (a / missing).unlink()
        r = subprocess.run(["bash", "-c", 'set -euo pipefail; . "$1"; tally_fw_src_ok "$2"', "h", str(LIB), str(a)],
                           capture_output=True, text=True)
        assert r.returncode == 1 and missing in r.stdout, (missing, r.stdout)


def test_the_grade_fails_without_the_s3_images():
    good = "FWVER 4\nFWBIN 438000\nFWS3 ok\nFLASHER ok\nCONF 600:root"
    def v(b):
        return subprocess.run(["bash", "-c", '. "$1"; tally_fw_verdict "$2" 4', "h", str(LIB), b],
                              capture_output=True, text=True).stdout.strip()
    assert v(good) == "ok"
    assert "ESP32-S3 images" in v(good.replace("FWS3 ok", "FWS3 missing"))
    assert "ESP32-S3 images" in v(good.replace("FWS3 ok\n", ""))  # an old gather (no FWS3 line) is not ok

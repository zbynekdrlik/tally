"""issue 1579 (dcontroller#202): strih-tally's rig-service `/api/status`, one tally link per lamp."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally_decision as d  # noqa: E402


def _lamp(name, ip="10.77.9.177", joins=(100.0,)):
    return {"name": name, "ip": ip, "joins": list(joins)}


def _status(**kw):
    args = dict(app="strih-tally", version="v", run_id="r", obs_connected=True, pgm=3, pvw=5,
                program_scene="Cam 3", preview_scene="Cam 5", lamps=[], now=1000.0)
    args.update(kw)
    return d.status_json(**args)


def test_the_lamp_id_is_the_join_name_suffix():
    assert d.lamp_id("ESP-61B812-1") == 1
    assert d.lamp_id("ESP-DE3852-7") == 7
    assert d.lamp_id("ESP Tally") is None
    assert d.lamp_id("ESP-x-0") is None


def test_one_link_per_lamp_to_its_cambox_with_the_live_colour():
    st = _status(lamps=[_lamp("ESP-A-3"), _lamp("ESP-B-5", "10.77.9.154"), _lamp("ESP-C-1", "10.77.9.150")])
    links = {l["id"]: l for l in st["links"]}
    assert set(links) == {"ESP-A-3", "ESP-B-5", "ESP-C-1"}
    assert links["ESP-A-3"]["to"] == "cam3" and links["ESP-A-3"]["kind"] == "tally"
    assert links["ESP-A-3"]["direction"] == "down"
    assert links["ESP-A-3"]["detail"] == "program · Cam 3"
    assert links["ESP-B-5"]["detail"] == "preview · Cam 5"
    assert links["ESP-C-1"]["detail"] == "off"
    assert all(l["health"] == "ok" and l["problems"] == [] for l in links.values())
    assert st["health"] == "ok" and st["problems"] == []
    assert st["app"] == "strih-tally" and st["pgm"] == 3 and st["pvw"] == 5


def test_a_lamp_that_keeps_reconnecting_is_a_warn():
    # issue 1578: the lamps lost the WebSocket every ~21 s at the events and nobody saw it
    flappy = _lamp("ESP-A-3", joins=[500.0, 700.0, 900.0])
    st = _status(lamps=[flappy])
    link = st["links"][0]
    assert link["health"] == "warn" and "3 connects in the last 10 min" in link["problems"][0]
    assert st["health"] == "warn" and st["problems"]
    old = _lamp("ESP-A-3", joins=[100.0, 200.0, 950.0])   # two of them older than 10 min
    assert _status(lamps=[old])["links"][0]["health"] == "ok"


def test_obs_gone_is_bad_and_every_lamp_is_off():
    st = _status(obs_connected=False, lamps=[_lamp("ESP-A-3")])
    assert st["health"] == "bad" and any("OBS" in p for p in st["problems"])
    assert st["links"][0]["detail"] == "off"


def test_a_lamp_without_a_camera_id_has_no_target():
    st = _status(lamps=[_lamp("ESP Tally")])
    assert st["links"][0]["to"] is None and st["links"][0]["health"] == "warn"


def test_a_lettered_lamp_carries_its_letter_board_and_who_drives_it():
    """issue 1587 (owner 11.12.2026: a place to set which letter shows which camera): dcontroller draws
    the table from /api/status, so each link names the light's letter, board, firmware and whether a
    cambox drives it (USB) or it runs on WiFi; the status lists the numbers the owner gave per letter
    and how to send one."""
    lamps = [dict(_lamp("ESP-412110-3"), letter="B", src="nvs", board="esp32s3", fw=10),
             dict(_lamp("ESP-411838-2", "10.77.9.171"), letter="A", src="usb", board="esp32s3", fw=10),
             _lamp("ESP-61B812-1", "10.77.9.72")]
    st = _status(lamps=lamps, wanted={"B": 3, "C": 4})
    links = {l["id"]: l for l in st["links"]}
    assert links["ESP-412110-3"]["letter"] == "B" and links["ESP-412110-3"]["driven_by"] == "wifi"
    assert links["ESP-412110-3"]["board"] == "esp32s3" and links["ESP-412110-3"]["fw"] == 10
    assert links["ESP-411838-2"]["driven_by"] == "cambox"
    assert links["ESP-61B812-1"]["letter"] is None and links["ESP-61B812-1"]["driven_by"] is None
    assert st["wanted"] == {"B": 3, "C": 4}
    assert "SET-ID-OF <A-Z> <1-99>" in st["set_number"]


def test_the_status_without_wishes_has_an_empty_table():
    assert _status()["wanted"] == {}

"""issue 1587: a cambox USB bridge (`<cambox>-usb`) in `/api/status` is the light on that cambox's USB.

Poprad concert 12.12.2026 14:53: the owner plugged light A into cam7's USB; cambox-tally joined the relay
as `CAM7-usb` and status_json showed it as a lamp with `to: None` and the warn "no camera number in its
JOIN name, it lights nothing" -- false, the light worked over USB (src=usb id=7).
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally_decision as d  # noqa: E402


def _lamp(name, ip="10.77.9.67", joins=(100.0,)):
    return {"name": name, "ip": ip, "joins": list(joins)}


def _status(**kw):
    args = dict(app="strih-tally", version="v", run_id="r", obs_connected=True, pgm=7, pvw=3,
                program_scene="Cam 7", preview_scene="Cam 3", lamps=[], now=1000.0)
    args.update(kw)
    return d.status_json(**args)


def test_the_live_cam7_bridge_maps_to_cam7_driven_by_its_cambox_without_a_warn():
    st = _status(lamps=[_lamp("CAM7-usb")])
    link = st["links"][0]
    assert link["to"] == "cam7"
    assert link["driven_by"] == "cambox"
    assert link["health"] == "ok" and link["problems"] == []
    assert link["detail"] == "program · Cam 7"
    assert st["health"] == "ok" and st["problems"] == []


def test_a_lower_case_bridge_name_maps_the_same():
    link = _status(lamps=[_lamp("cam3-usb", "10.77.9.63")])["links"][0]
    assert link["to"] == "cam3" and link["driven_by"] == "cambox"
    assert link["detail"] == "preview · Cam 3" and link["health"] == "ok"


def test_a_bridge_whose_host_has_no_camera_number_still_warns():
    link = _status(lamps=[_lamp("strihbox-usb")])["links"][0]
    assert link["to"] is None and link["health"] == "warn"
    assert link["detail"] == "off"


def test_a_flapping_bridge_still_warns():
    link = _status(lamps=[_lamp("CAM7-usb", joins=[500.0, 700.0, 900.0])])["links"][0]
    assert link["to"] == "cam7" and link["health"] == "warn"
    assert "3 connects in the last 10 min" in link["problems"][0]


def test_a_wifi_light_named_like_a_bridge_number_is_unchanged():
    # the ESP JOIN name's `-<n>` suffix rule stays as it was
    link = _status(lamps=[_lamp("ESP-61B812-7", "10.77.9.177")])["links"][0]
    assert link["to"] == "cam7" and link["driven_by"] is None

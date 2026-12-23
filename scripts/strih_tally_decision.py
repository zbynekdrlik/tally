"""issue 1417: which camera a strih scene lights on the tally lights. Pure, no I/O.

Owner rule (12.10.2026): a scene lights camera n when its enabled content, nested scenes and groups
included, holds exactly ONE distinct camera n; anything else (no camera, several) lights nothing (0).
A camera is identified by the NDI source name `CAM<n> (...)` of an ndi_source input, or the
`jxs_camera` setting of a JPEG XS input (issue 1536), never by the OBS input name.

The service (scripts/strih_tally.py) builds the inputs from obs-websocket:
  * tree: scene OR group name -> its items, each {"name", "kind": "scene"|"group"|"input", "enabled"};
  * cameras: input name -> camera number, only for inputs whose NDI source is a camera.
"""
import re

_CAM = re.compile(r"^CAM(\d+) \(")


def camera_of_ndi_name(ndi_name):
    """`CAM<n> (...)` -> n, anything else (a program feed, a CG sender, None) -> 0."""
    m = _CAM.match(ndi_name or "")
    return int(m.group(1)) if m else 0


NDI_INPUT_KIND = "ndi_source"
JXS_INPUT_KIND = "camera_box_jxs_source"


def camera_of_input(kind, settings):
    """The camera an input shows: an ndi_source by its NDI source name `CAM<n> (...)`, a JPEG XS
    input (issue 1536, PP 18.11.2026) by its integer `jxs_camera` setting; anything else -> 0."""
    if kind == NDI_INPUT_KIND:
        return camera_of_ndi_name(settings.get("ndi_source_name"))
    if kind == JXS_INPUT_KIND:
        v = settings.get("jxs_camera")
        return v if type(v) is int and v > 0 else 0
    return 0


def cameras_in(scene, tree, cameras, _seen=None):
    """The set of distinct cameras the ENABLED content of `scene` holds, recursively.

    One `seen` set is shared across siblings on purpose: a scene reached twice holds the same
    cameras (counted once), and a scene cycle stops.
    """
    seen = set() if _seen is None else _seen
    if scene is None or scene in seen:
        return set()
    seen.add(scene)
    found = set()
    for it in tree.get(scene, []):
        if not it.get("enabled", True):
            continue
        if it["kind"] in ("scene", "group"):
            found |= cameras_in(it["name"], tree, cameras, seen)
        elif cameras.get(it["name"], 0):
            found.add(cameras[it["name"]])
    return found


def camera_of_scene(scene, tree, cameras):
    """Exactly one distinct camera -> it, else 0."""
    found = cameras_in(scene, tree, cameras)
    return next(iter(found)) if len(found) == 1 else 0


def state_of(program, preview, studio, tree, cameras):
    """(pgm, pvw). Studio mode off -> no preview (0)."""
    pvw = camera_of_scene(preview, tree, cameras) if studio else 0
    return (camera_of_scene(program, tree, cameras), pvw)


_VS_CAMERA = re.compile(r"cam([1-9][0-9]?)")


def vswitcher_state(state):
    """(pgm, pvw) of a vswitcher API v1 state (tally#14). `tally` lists the cameras really seen, by the ids
    `cam<n>`. One is the lit one; of several (a fade) the camera of `program` / `preview` is, which is the
    fade's target from its first frame; with Moderatori there, the camera in it. Else none (0)."""
    def lit(seen, main):
        if main == "moderatori":
            main = (state.get("moderatori") or {}).get("camera")
        cams = {i: int(m.group(1)) for i in seen if (m := _VS_CAMERA.fullmatch(i))}
        return next(iter(cams.values())) if len(cams) == 1 else cams.get(main, 0)

    tally = state["tally"]
    return (lit(tally["program"], state.get("program")), lit(tally["preview"], state.get("preview")))


def full_messages(state):
    """The whole state, preview first: the firmware keeps the previous program camera on PGM."""
    pgm, pvw = state
    return [f"TALLY-PVW {pvw}", f"TALLY-PGM {pgm}"]


def messages(prev, new):
    """The texts for a state change, TALLY-PVW before TALLY-PGM; nothing when unchanged."""
    if prev is None:
        return full_messages(new)
    out = []
    if prev[1] != new[1]:
        out.append(f"TALLY-PVW {new[1]}")
    if prev[0] != new[0]:
        out.append(f"TALLY-PGM {new[0]}")
    return out


# The Poprad tally lights (owner 14.10.2026) run a firmware build that dials tally.lan and reads the
# 2ME form `TALLY-PVW2 <n>` / `TALLY-PGM2 <n>` (Companion there sends that form); the firmware in
# tally/esp reads `TALLY-PVW <n>` / `TALLY-PGM <n>` and ignores the other. Every PVW / PGM frame goes
# out in both forms, each right after its plain twin, so PVW still precedes PGM in both.
ME2_ALIASES = {"TALLY-PVW": "TALLY-PVW2", "TALLY-PGM": "TALLY-PGM2"}


def with_me2_aliases(texts):
    """Each `TALLY-PVW n` / `TALLY-PGM n` followed by its 2ME twin; every other text unchanged."""
    out = []
    for text in texts:
        out.append(text)
        cmd, sep, arg = text.partition(" ")
        if sep and cmd in ME2_ALIASES:
            out.append(f"{ME2_ALIASES[cmd]} {arg}")
    return out


# --- the rig-service status (issue 1579, dcontroller#202, airuleset rules/av-rig-services.md) ----------

FLAP_WINDOW_S = 600.0   # a lamp's connects counted over the last 10 min
FLAP_WARN = 3           # this many connects in the window = the lamp keeps losing its WebSocket (issue 1578)


def lamp_id(join_name):
    """The camera number of a lamp: the `-<n>` suffix of its JOIN name (DIP switch id), else None."""
    head, sep, tail = (join_name or "").rpartition("-")
    if not sep or not head or not tail.isdigit() or int(tail) < 1:
        return None
    return int(tail)


_BRIDGE_CAMERA = re.compile(r"[Cc][Aa][Mm]([0123456789]{1,2})-usb")


def bridge_camera(join_name):
    """The camera of a cambox USB bridge (issue 1587): `CAM7-usb` / `cam3-usb` -> 7 / 3, else None."""
    m = _BRIDGE_CAMERA.fullmatch(join_name or "")
    return int(m.group(1)) if m and int(m.group(1)) >= 1 else None


def _lamp_link(lamp, obs_connected, pgm, pvw, program_scene, preview_scene, now):
    bridge = is_bridge(lamp["name"])
    n = bridge_camera(lamp["name"]) if bridge else lamp_id(lamp["name"])
    problems = []
    if n is None:
        what = "no camera number in its cambox name" if bridge else "no camera number in its JOIN name"
        problems.append(f"{lamp['name']} ({lamp['ip']}): {what}, it lights nothing")
    recent = [t for t in lamp.get("joins", ()) if now - t <= FLAP_WINDOW_S]
    if len(recent) >= FLAP_WARN:
        problems.append(f"{lamp['name']} ({lamp['ip']}): {len(recent)} connects in the last 10 min "
                        "(the lamp keeps losing its WebSocket)")
    if not obs_connected or n is None:
        detail = "off"
    elif n == pgm:
        detail = f"program · {program_scene}"
    elif n == pvw:
        detail = f"preview · {preview_scene}"
    else:
        detail = "off"
    src = "usb" if bridge else lamp.get("src")   # a bridge IS the cambox driving its USB light
    return {"id": lamp["name"], "to": f"cam{n}" if n is not None else None, "kind": "tally",
            "direction": "down", "health": "warn" if problems else "ok", "problems": problems,
            "detail": detail, "ip": lamp["ip"],
            # issue 1587: the owner's table -- the light's letter, board, firmware, and who sets its number
            "letter": lamp.get("letter"), "board": lamp.get("board"), "fw": lamp.get("fw"),
            "driven_by": None if src is None else ("cambox" if src == "usb" else "wifi"),
            # tally#1 + tally#2 (firmware v12): the light's own last LINK report, None until one came
            "rssi_dbm": lamp.get("rssi_dbm"), "temp_c": lamp.get("temp_c")}


SET_NUMBER_HOW = ("send the text `SET-ID-OF <A-Z> <1-99>` over this service's WebSocket (port 9240); the light "
                  "with that letter takes the number when it is on WiFi (now, or when it next joins); a light a "
                  "cambox drives keeps the cambox's number")


# where program + preview come from; `obs_connected` in the status = the one in use is connected
SOURCE_NAMES = {"obs": "the strih OBS", "vswitcher": "vswitcher"}


def status_json(app, version, run_id, obs_connected, pgm, pvw, program_scene, preview_scene, lamps, now,
                wanted=None, drivers=None, source="obs"):
    """The `/api/status` body: the service's own health judgement + one tally link per connected lamp,
    + the numbers the owner gave per letter (issue 1587)."""
    links = [_lamp_link(lp, obs_connected, pgm, pvw, program_scene, preview_scene, now)
             for lp in sorted(lamps, key=lambda x: x["name"])]
    problems = []
    if not obs_connected:
        problems.append(f"{SOURCE_NAMES[source]} is not connected: every lamp shows gray")
    for link in links:
        problems += link["problems"]
    health = "bad" if not obs_connected else ("warn" if problems else "ok")
    return {"app": app, "version": version, "run_id": run_id, "health": health, "problems": problems,
            "pgm": pgm, "pvw": pvw, "program_scene": program_scene, "preview_scene": preview_scene,
            "source": source, "obs_connected": obs_connected, "links": links,
            "wanted": dict(sorted((wanted or {}).items())), "set_number": SET_NUMBER_HOW,
            # each letter's LAST-SEEN driver, also for a light that is off now (dcontroller#246)
            "drivers": dict(sorted((drivers or {}).items()))}


# --- issue 1578 v3: the light list, duplicate ids, the OTA update ----------------------------------

OTA_EVERY_S = 3600.0   # one OTA attempt per light per hour, never a tight retry
_JOIN_FIELD = re.compile(r"^(id|src|fw|board|letter)=(\S{1,16})$")
# Where a light's id came from (issue 1587): usb = a cambox's SET-ID this power-on (the cambox drives
# and updates it), dip = the ESP8266's switches, nvs = the ESP32-S3's stored SET-ID, none = an
# ESP32-S3 never assigned. Only usb is a cambox's light; the others run on their WiFi.
ID_SOURCES = ("usb", "dip", "nvs", "none")
WIFI_SOURCES = ("dip", "nvs", "none")
# issue 1587: per board, the image pushed over the air and the flasher dir whose espota.py pushes it
# (the esp32 core's espota authenticates with SHA-256, the esp8266 core's with MD5).
OTA_IMAGES = {
    "esp8266": ("tally-firmware.bin", "flasher"),
    "esp32s3": ("tally-firmware-esp32s3-ota.bin", "flasher/esp32s3"),
    "esp32c3": ("tally-firmware-esp32c3-ota.bin", "flasher/esp32s3"),  # tally#2: the same esp32 espota
}


def parse_join(text):
    """`JOIN <host> [id=<n>] [src=usb|dip|nvs|none] [fw=<v>] [board=<b>] [letter=<A-Z>]` -> (host, {"id": int,
    "src": str, "fw": int, "board": str, "letter": str}). A v1/v2 light sends only the host, a v3 light no board
    (fields absent); a field that does not parse is left out."""
    words = text.split()[1:]
    host = words[0] if words else ""
    fields = {}
    for w in words[1:]:
        m = _JOIN_FIELD.match(w)
        if not m:
            continue
        k, v = m.groups()
        if k in ("id", "fw"):
            if re.fullmatch(r"[0-9]+", v):
                fields[k] = int(v)
        elif k == "src":
            if v in ID_SOURCES:
                fields[k] = v
        elif k == "letter":  # v5 (issue 1587): one upper-case letter, the light's own name
            if re.fullmatch(r"[ABCDEFGHIJKLMNOPQRSTUVWXYZ]", v):
                fields[k] = v
        elif re.fullmatch(r"[a-z0-9]+", v):
            fields[k] = v
    return host, fields


_SET_ID_OF = re.compile(r"SET-ID-OF ([ABCDEFGHIJKLMNOPQRSTUVWXYZ]) ([0123456789]{1,2})")


def parse_set_id_of(text):
    """`SET-ID-OF <A-Z> <1..99>` -> (letter, n), else None (the firmware's own rule, issue 1587)."""
    m = _SET_ID_OF.fullmatch(text or "")  # `$` alone also matched before a trailing newline
    if not m or not 1 <= int(m.group(2)) <= 99:
        return None
    return m.group(1), int(m.group(2))


def wanted_text(wanted, fields):
    """The SET-ID-OF a JOINing light still needs (issue 1587, owner 11.12.2026): the last number the owner
    gave its letter, when it is on WiFi on another number. A cambox's light (src=usb) keeps the cambox's
    number; a light without a letter or already on the number gets None."""
    letter = fields.get("letter")
    if letter is None or letter not in wanted or fields.get("src") == "usb":
        return None
    if fields.get("id") == wanted[letter]:
        return None
    return f"SET-ID-OF {letter} {wanted[letter]}"


_LIGHT_LETTER = re.compile(r"LIGHT-LETTER ([0-9A-F]{6}) ([A-Z]|-)")
_LIGHT_MAC = re.compile(r"ESP-([0-9A-F]{6})(?:-[0-9]+)?")


def parse_light_letter(text):
    """A cambox's report of its light (tally#15): `LIGHT-LETTER <MAC's last 6> <A-Z|->` -> (mac, letter or
    None), else None."""
    m = _LIGHT_LETTER.fullmatch(text or "")
    return (m.group(1), None if m.group(2) == "-" else m.group(2)) if m else None


def mac_of_join(name):
    """The last 6 of the MAC in a light's JOIN name `ESP-<mac>[-<n>]`, else None."""
    m = _LIGHT_MAC.fullmatch(name or "")
    return m.group(1) if m else None


def letter_for(letters, taken, mac):
    """The letter of a light that has none: the one it had (`letters`: letter -> mac), else the first of A-Z
    that is neither there nor in `taken`, else None."""
    for letter, owner in letters.items():
        if owner == mac:
            return letter
    return next((c for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if c not in letters and c not in taken), None)


def driver_of(fields):
    """A JOIN's driver for the owner's table (issue 1587): cambox (src=usb, a cambox sets its number) or
    wifi (any other source); None without a letter or a source."""
    if fields.get("letter") is None or fields.get("src") is None:
        return None
    return "cambox" if fields["src"] == "usb" else "wifi"


def light_board(light):
    """A light's board: its JOIN board=, else esp8266 (every light before firmware v4 is one)."""
    return light.get("board") or "esp8266"


def is_bridge(name):
    """A cambox USB bridge joins as `<cambox>-usb`; it is not a light."""
    return (name or "").endswith("-usb")


def duplicate_ids(lights):
    """{id: sorted names} for every tally id two or more connected lights claim (lights: dicts with
    "name", "ip" and optional "id")."""
    by_id = {}
    for lt in lights:
        if lt.get("id"):
            by_id.setdefault(lt["id"], []).append("%s (%s)" % (lt["name"], lt["ip"]))
    return {i: sorted(n) for i, n in by_id.items() if len(n) > 1}


def ota_verdict(light, target, pgm, pvw, last_try, now):
    """Why a WiFi light is (not) updated over the air now: ("go", why) / ("wait", why) / ("never", why).

    Owner 8.12.2026: only a WiFi light (src dip, or nvs / none on an ESP32-S3: a USB light is the
    cambox's job) of a board with an OTA image (issue 1587), only firmware >= 3
    (ArduinoOTA came with v3; an older light needs USB once), only when older than the installed
    artifact, never STARTED while the light shows program or preview (red / green), and one attempt
    per light per hour. TEST and EVENT alike."""
    fw = light.get("fw")
    if target is None:
        return "never", "no tally firmware installed on this box"
    if fw is None or fw < 3:
        return "never", "firmware v%s predates OTA: plug it into a cambox USB once" % (fw or "1/2")
    if light.get("src") not in WIFI_SOURCES:
        return "never", "driven over USB: its cambox updates it"
    if light_board(light) not in OTA_IMAGES:
        return "never", "no OTA image for a %s light" % light_board(light)
    if fw >= target:
        return "never", "current (v%d)" % fw
    if light.get("id") in (pgm, pvw) and light.get("id"):
        return "wait", "on air (pgm=%d pvw=%d): the update waits for gray" % (pgm, pvw)
    if last_try is not None and now - last_try < OTA_EVERY_S:
        return "wait", "tried %.0f min ago: next try after an hour" % ((now - last_try) / 60)
    return "go", "update v%d -> v%d" % (fw, target)


# --- tally#1 + tally#2 (firmware v12): the light's link report ------------------------------------------

_LINK_FIELD = re.compile(r"^(rssi|temp)=(-?[0-9]{1,3})$")


def parse_link(text):
    """`LINK rssi=<dBm> [temp=<C>]` (a v12 light, every 10 s) -> {"rssi_dbm": int, "temp_c": int}; a field
    that does not parse (or is out of range) is left out; unknown fields are ignored."""
    out = {}
    for w in text.split()[1:]:
        m = _LINK_FIELD.match(w)
        if not m:
            continue
        k, v = m.group(1), int(m.group(2))
        if k == "rssi" and -120 <= v <= 0:
            out["rssi_dbm"] = v
        elif k == "temp" and -40 <= v <= 150:
            out["temp_c"] = v
    return out

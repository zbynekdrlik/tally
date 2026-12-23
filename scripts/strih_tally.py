#!/usr/bin/env python3
"""strih-tally: the camera tally lights driven by the strih OBS (issue 1417).

Spec: docs/superpowers/specs/2026-10-12-strih-tally-design.md. One process per Linux strih box
(strih-snv, strih-pp), installed by setup-strih step 16f as strih-tally.service, graded by
verify-strih item 42 (scripts/lib/strih-tally.sh).

  * A WebSocket RELAY on :9240 (the WsTally protocol the ESP8266 firmware in tally/esp/ speaks; the
    firmware hard-codes `atemrpi.local:9240`, path `/`). Plain-text frames:
      - `JOIN <hostname>`        tally -> server, logged with the peer IP;
      - `TALLY-PVW <n>`          preview camera n (0 = none);
      - `TALLY-PGM <n>`          program camera n (0 = none); the firmware keeps the previous one;
      - `TALLY-TRS`              a transition is running;
      - `TALLY-LOCK 1|0`, `SET-LUMINANCE <16..255>` from another client (Companion).
    A protocol text a client sends goes to every OTHER client, never back to the sender; anything else
    is dropped (logged once per client), and a frame over MAX_FRAME_BYTES closes its sender (the
    firmware copies a whole frame into its small heap). A new client gets the current TALLY-PVW +
    TALLY-PGM at once; every client gets them again every 10 s (mid-fade only TALLY-PVW + TALLY-TRS,
    never TALLY-PGM, which would shift the firmware's stored program). The frames to one client never
    interleave (one lock per connection).
  * An obs-websocket 5 CLIENT to ws://127.0.0.1:4455 (the strih OBS runs without WS auth). It reads
    studio mode, the program + preview scene and the scene tree; a program / preview / studio-mode
    event re-reads those three, a scene-item / scene-list / input event the whole tree (events queued
    meanwhile are handled in ONE re-read). The scene -> camera rule is the pure
    scripts/strih_tally_decision.py.
  * TRANSITIONS: SceneTransitionStarted sends TALLY-TRS, and TALLY-TRS follows every state change
    while the transition runs (the firmware recolours on TALLY-PGM, so the TRS must come after it).
    SceneTransitionEnded / SceneTransitionVideoEnded (or TRANSITION_MAX_S without either) sends the
    full state again, which puts the lights back to red / green / gray.
  * VSWITCHER (tally#14): with `--vswitcher <ws url>` the service follows vswitcher's API v1 instead of OBS
    (never both). The whole state comes first, then each change; `tally` names the cameras really seen,
    so no scene is read (strih_tally_decision.vswitcher_state). A gap in `rev` asks for the whole state;
    VSWITCHER_SILENT_S without a word = a dead connection. A running fade sends TALLY-TRS as above.
  * OBS GONE (or vswitcher): retry every 2 s; once OBS has been unreachable (a hung OBS: unanswered WS keepalive
    pings, ~10 s) for 10 s -> TALLY-PVW 0 + TALLY-PGM 0 ONCE (no stale on-air red).
  * `GET /state` on the same port (the websockets process_request hook: a plain HTTP request is
    answered, a WS upgrade proceeds) -> JSON {pgm, pvw, program_scene, preview_scene, studio_mode,
    obs_connected, camera_inputs, tallies, source}; obs_connected = the source in use is connected.
  * `GET /api/status` (issue 1579): the rig-service contract for dcontroller -- health, problems and one
    `tally` link per connected lamp (to = cam<n>, detail = program/preview/off; warn after 3 connects
    in 10 min).

  * LIGHTS (issue 1578 v3): a v3 light JOINs as `JOIN <host> id=<n> src=usb|dip fw=<v>`, a v4 one
    adds `board=esp8266|esp32s3` and an ESP32-S3 says src=nvs|none for a stored / no id (issue 1587)
    (strih_tally_decision.parse_join); /state lists every connected light (a `<cambox>-usb` bridge is
    not one) and the tally ids two lights claim, which are logged on every change. A WiFi (not usb)
    light on firmware >= 3 older than the installed artifact (/usr/local/lib/camera-box/tally) is
    updated over the air with its board's image and espota.py (strih_tally_decision.OTA_IMAGES: the
    esp8266 one, or the esp32 core's for an ESP32-S3): never STARTED while that camera shows program
    or preview, one attempt per light per hour, bounded (OTA_TIMEOUT_S), logged; the OTA password
    (OTA= of the systemd credential `tally-wifi`) reaches espota on stdin, never argv. TEST and
    EVENT alike (owner 8.12.2026).

  * RIG-SERVICE CONTRACT v2 (tally#5, dcontroller#260): `GET /api/status` + `PUT /api/state` on :9247
    (scripts/rig_contract.py, a port of its own: websockets serves GET only). `machine` from mediabox's
    /etc/mediabox/machine.json (else --machine-name / --machine-address). OFF = the OBS client, the
    resend / gray / OTA loops stopped and the :9240 relay closed (every light disconnected, nothing sent
    to the rig, no OBS read); the contract API stays up and reports off. Off is kept in the unit's
    StateDirectory (state.json), so it survives a restart and a reboot.

One log line per state change, tally JOIN/leave, OBS connect/disconnect, transition and gray fallback.
"""
import argparse
import asyncio
import collections
import hashlib
import json
import logging
import os
import signal
import sys
import time

import rig_contract
import strih_tally_decision as decision
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

LOG = logging.getLogger("strih-tally")


class QuietStateReads(logging.Filter):
    """Issue 1578 (11.12.2026): drop websockets' `connection rejected (200 OK)` INFO line, logged for every
    successful plain HTTP answer of process_request (`GET /state`, `/api/status`). bkshading reads /state
    about three times a second, which put 41 387 such lines in 3 h into the journal and buried the lights'
    JOIN / LEAVE. A real refusal (any other status) and every connection open / close line stay."""

    def filter(self, record):
        return not (record.msg == "connection rejected (%d %s)" and record.args and record.args[0] == 200)


def quiet_state_reads():
    """Install QuietStateReads once on the websockets server logger."""
    log = logging.getLogger("websockets.server")
    if not any(isinstance(f, QuietStateReads) for f in log.filters):
        log.addFilter(QuietStateReads())

# obs-websocket 5 event subscription: Scenes (4) + Inputs (8) + Transitions (16) + SceneItems (128)
# + Ui (1024, StudioModeStateChanged).
EVENT_SUBSCRIPTIONS = 4 + 8 + 16 + 128 + 1024
# Events after which the program / preview / studio mode are read again (a cheap read).
LIGHT_EVENTS = frozenset({
    "CurrentProgramSceneChanged", "CurrentPreviewSceneChanged", "StudioModeStateChanged",
})
# Events that can change which camera a scene holds: the whole scene tree is read again.
TREE_EVENTS = frozenset({
    "SceneItemCreated", "SceneItemRemoved", "SceneItemEnableStateChanged", "SceneListChanged",
    "SceneNameChanged", "InputSettingsChanged", "InputNameChanged",
})
TRANSITION_START = "SceneTransitionStarted"
TRANSITION_ENDS = frozenset({"SceneTransitionEnded", "SceneTransitionVideoEnded"})
# A transition whose end event never came (an interrupted one) is ended after this long.
TRANSITION_MAX_S = 15.0
# The texts the relay passes on: the firmware's commands + JOIN.
# issue 1587 (owner 11.12.2026): SET-ID-OF <letter> <n> re-assigns a light on WiFi by its letter; every
# light gets it, only the one with that letter takes it (scripts/tally-set-id-of.py sends it).
RELAY_COMMANDS = frozenset({"JOIN", "TALLY-PGM", "TALLY-PVW", "TALLY-TRS", "TALLY-LOCK", "SET-LUMINANCE",
                            "SET-ID-OF"})
# A WsTally frame is a short command line; the ESP8266 copies a whole frame into an Arduino String.
MAX_FRAME_BYTES = 256
JOIN_NAME_MAX = 64
REQUEST_TIMEOUT_S = 10.0
SEND_TIMEOUT_S = 2.0
# tally#1: the keepalive to a light. A light on a stalling WiFi waits 30 s for the relay (firmware v18,
# TALLY_RELAY_SILENT_MS); the websockets default of 20 s for its pong would cut it here before that.
LIGHT_PING_S = 20.0
LIGHT_PONG_S = 40.0
# WS keepalive to OBS: a hung OBS (TCP open, nothing answering) is dropped within ~10 s.
OBS_PING_S = 5.0
VSWITCHER_SILENT_S = 3.0  # vswitcher says `alive` every second; this long without a word = dead (its API.md)
NDI_INPUT_KIND = "ndi_source"
FIRMWARE_DIR = "/usr/local/lib/camera-box/tally"
OTA_CHECK_S = 5.0
OTA_TIMEOUT_S = 150.0
# tally#2: espota's rc 0 only says the image was sent. The light's JOIN with the new firmware within this
# long after it is the proof: the reboot (~10 s) plus a few 20 s WiFi join tries.
OTA_CONFIRM_S = 120.0
OTA_HOST_PORT = 9241   # espota's fixed TCP port the light connects back to (one OTA at a time)
# The OTA child: espota.serve from the board's flasher dir, the password read from stdin. The esp32
# core's espota (issue 1587) takes md5_target before the file (False = its SHA-256 authentication),
# and its serve() reads the module globals TIMEOUT / PROGRESS that only its own main() sets: they get
# main()'s defaults here (checked against the 3.3.13 espota.py, which died with a NameError without).
OTA_RUNNER = (
    "import inspect, logging, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import espota\n"
    "for k, v in (('TIMEOUT', 10), ('PROGRESS', False)):\n"
    "    if not hasattr(espota, k):\n"
    "        setattr(espota, k, v)\n"
    "logging.basicConfig(level=logging.INFO, format='%(message)s')\n"
    "pw = sys.stdin.readline().rstrip('\\n')\n"
    "a = [sys.argv[2], '0.0.0.0', 8266, int(sys.argv[3]), pw]\n"
    "if 'md5_target' in inspect.signature(espota.serve).parameters:\n"
    "    a.append(False)\n"
    "sys.exit(espota.serve(*a, sys.argv[4]))\n"
)


def read_ota_password(path):
    """OTA= of the tally-wifi credential file, "" when absent/unreadable."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f.read().splitlines():
                k, sep, v = line.partition("=")
                if sep and k == "OTA":
                    return v
    except OSError:
        return ""
    return ""


def read_target(fwdir):
    """(FIRMWARE_VERSION, bin path) of the installed artifact, (None, None) when incomplete."""
    try:
        with open(os.path.join(fwdir, "FIRMWARE_VERSION"), encoding="ascii") as f:
            ver = int(f.read().strip())
    except (OSError, ValueError):
        return None, None
    binp = os.path.join(fwdir, "tally-firmware.bin")
    if not (os.path.isfile(binp) and os.path.isfile(os.path.join(fwdir, "flasher", "espota.py"))):
        return None, None
    return ver, binp


def ota_image(fwdir, board):
    """(image, flasher dir) a light of this board is pushed with, or None when the installed artifact
    lacks either (issue 1587)."""
    spec = decision.OTA_IMAGES.get(board)
    if spec is None:
        return None
    binp, flasher = os.path.join(fwdir, spec[0]), os.path.join(fwdir, spec[1])
    if not (os.path.isfile(binp) and os.path.getsize(binp) > 0 and os.path.isfile(os.path.join(flasher, "espota.py"))):
        return None
    return binp, flasher


class ObsRequestError(RuntimeError):
    """An obs-websocket request answered with result false."""


class ObsSession:
    """One obs-websocket 5 connection: requests one at a time, events read meanwhile are queued."""

    def __init__(self, ws):
        self.ws = ws
        self.events = collections.deque()
        self._next_id = 0

    async def _recv(self):
        return json.loads(await asyncio.wait_for(self.ws.recv(), REQUEST_TIMEOUT_S))

    async def identify(self):
        hello = await self._recv()
        if hello.get("op") != 0:
            raise RuntimeError(f"expected obs-websocket Hello (op 0), got op {hello.get('op')}")
        if (hello.get("d") or {}).get("authentication"):
            raise RuntimeError("obs-websocket asks for a password; strih-tally runs without one")
        await self.ws.send(json.dumps({"op": 1, "d": {"rpcVersion": 1, "eventSubscriptions": EVENT_SUBSCRIPTIONS}}))
        ident = await self._recv()
        if ident.get("op") != 2:
            raise RuntimeError(f"expected obs-websocket Identified (op 2), got op {ident.get('op')}")

    async def request(self, request_type, data=None):
        self._next_id += 1
        rid = f"tally-{self._next_id}"
        msg = {"op": 6, "d": {"requestType": request_type, "requestId": rid}}
        if data is not None:
            msg["d"]["requestData"] = data
        await self.ws.send(json.dumps(msg))
        while True:
            m = await self._recv()
            d = m.get("d") or {}
            if m.get("op") == 5:
                self.events.append(d)
            elif m.get("op") == 7 and d.get("requestId") == rid:
                status = d.get("requestStatus") or {}
                if not status.get("result"):
                    raise ObsRequestError(
                        f"{request_type} failed: code {status.get('code')} {status.get('comment', '')}".strip())
                return d.get("responseData") or {}

    async def next_batch(self):
        """The queued events, or wait for the next one; then every event already queued behind it."""
        if not self.events:
            while True:
                # no timeout: an idle OBS sends nothing; the WS keepalive pings detect a dead OBS
                m = json.loads(await self.ws.recv())
                if m.get("op") == 5:
                    self.events.append(m.get("d") or {})
                    break
        batch = list(self.events)
        self.events.clear()
        return batch


def _scene_name(resp, key):
    return resp.get(key) or resp.get("sceneName")


def _item_kind(it):
    if it.get("isGroup"):
        return "group"
    return "scene" if it.get("sourceType") == "OBS_SOURCE_TYPE_SCENE" else "input"


def _items(resp):
    return [{"name": it.get("sourceName"), "kind": _item_kind(it),
             "enabled": bool(it.get("sceneItemEnabled", True))} for it in resp.get("sceneItems", [])]


def _version():
    """The deployed build: the first 12 hex of this file's sha256 (installed flat, no package version)."""
    with open(__file__, "rb") as fh:
        return "sha256:" + hashlib.sha256(fh.read()).hexdigest()[:12]


def clean_name(raw):
    """A JOIN hostname as logged and shown: printable characters only, at most JOIN_NAME_MAX."""
    return "".join(ch for ch in raw if ch.isprintable()).strip()[:JOIN_NAME_MAX]


def read_table(path, what, shape):
    """The JSON object in `path`; {} when there is no file yet. A broken file (not JSON, not an object)
    is logged and renamed to `<path>.bad`, so the next save cannot overwrite it -- the relay always
    starts (issue 1587 review)."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        return set_aside(path, what, f"unreadable ({exc})")
    if not isinstance(raw, dict):
        return set_aside(path, what, f"is not a {shape} table")
    return raw


def set_aside(path, what, why):
    bad = f"{path}.bad"
    try:
        os.replace(path, bad)
    except OSError as exc:
        LOG.warning("%s %s %s: starting with none (not kept aside: %s)", what, path, why, exc)
        return {}
    LOG.warning("%s %s %s: starting with none, the file kept as %s", what, path, why, bad)
    return {}


def load_wanted(path):
    """The owner's numbers per letter from `path` (issue 1587); {} when there is no file yet. A broken
    file is kept aside (`read_table`). Only A-Z -> 1..99 entries are kept."""
    raw = read_table(path, "tally wishes", "letter -> camera")
    wanted = {}
    for k, v in raw.items():
        wish = decision.parse_set_id_of(f"SET-ID-OF {k} {v}") if isinstance(v, int) else None
        if wish:
            wanted[wish[0]] = wish[1]
    LOG.info("tally wishes from %s: %s", path, " ".join(f"{k}={v}" for k, v in sorted(wanted.items())) or "none")
    return wanted


def save_json_table(path, table, what):
    """Write a letter table atomically (a temp file + rename); a failure is logged, the table stays in memory."""
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dict(sorted(table.items())), f)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())  # on disk before the rename: a power cut never leaves an empty table
        os.replace(tmp, path)
    except OSError as exc:
        LOG.warning("%s not saved to %s (%s): kept until the next restart only", what, path, exc)


def save_wanted(path, wanted):
    save_json_table(path, wanted, "tally wishes")


def load_drivers(path):
    """Each letter's last-seen driver from `path` (issue 1587); {} when there is none yet. A broken file is
    kept aside (`read_table`); only A-Z -> cambox / wifi entries are kept."""
    raw = read_table(path, "tally drivers", "letter -> driver")
    return {k: v for k, v in raw.items()
            if isinstance(k, str) and len(k) == 1 and "A" <= k <= "Z" and v in ("cambox", "wifi")}


def load_letters(path):
    """Which light has which letter, from `path` (tally#15): letter -> the last 6 of its MAC; {} when there is
    none yet. A broken file is kept aside (`read_table`)."""
    raw = read_table(path, "tally letters", "letter -> light")
    return {k: v for k, v in raw.items() if decision.parse_light_letter(f"LIGHT-LETTER {v} {k}")}


class Tally:
    def __init__(self, obs_url, resend_s=10.0, obs_loss_s=10.0, retry_s=2.0, firmware_dir=FIRMWARE_DIR,
                 ota_password="", ota_port=OTA_HOST_PORT, wanted_path=None, vswitcher_url=None):
        self.obs_url = obs_url
        self.vswitcher_url = vswitcher_url              # tally#14: given = followed instead of OBS
        self.source = "vswitcher" if vswitcher_url else "obs"
        self.firmware_dir = firmware_dir
        self.ota_password = ota_password
        self.ota_port = ota_port
        self.lights = {}       # conn -> {"name", "ip", "id", "src", "fw"} (issue 1578 v3)
        self.dups = {}
        self.ota_tried = {}    # light ip -> monotonic time of its last OTA attempt
        self.ota_pending = {}  # light ip -> {"name", "target", "until", "tail"}: pushed, not yet back (tally#2)
        self._ota_said = {}    # light ip -> the last verdict logged (one line per change)
        self.resend_s = resend_s
        self.obs_loss_s = obs_loss_s
        self.retry_s = retry_s
        self.clients = set()
        self.joined = {}
        self.join_times = {}   # JOIN name -> monotonic connect times (issue 1579 flap warn)
        # letter -> the camera the owner last gave it (issue 1587), for a light off then; kept in
        # wanted_path (the unit's StateDirectory) so a restart before that light comes on keeps it
        self.wanted_path = wanted_path
        self.wanted = load_wanted(wanted_path) if wanted_path else {}
        # letter -> its last JOIN's driver (cambox / wifi), next to the wishes (drivers.json): the owner's
        # table needs it for a light that is off too (dcontroller#246)
        self.drivers_path = os.path.join(os.path.dirname(wanted_path), "drivers.json") if wanted_path else None
        self.drivers = load_drivers(self.drivers_path) if self.drivers_path else {}
        # letter -> the light that has it (letters.json), so a new light gets a free one (tally#15)
        self.letters_path = os.path.join(os.path.dirname(wanted_path), "letters.json") if wanted_path else None
        self.letters = load_letters(self.letters_path) if self.letters_path else {}
        self.run_id = f"{os.getpid()}-{int(time.time())}"
        self._locks = {}
        self._ignored = set()
        self.program = None
        self.preview = None
        self.studio = False
        self.tree = {}
        self.cameras = {}
        self.state = None
        self.obs_connected = False
        self.last_obs_ok = time.monotonic()
        self.gray_sent = False
        self.in_transition = False
        self.transition_since = 0.0
        self._obs_ws = None
        self._tasks = []
        self._server = None
        self._listen = None     # (host, port) of the relay, kept to start it again after an off
        self.on = True          # the contract's on/off (tally#5); the relay + loops run only while on
        self._switching = asyncio.Lock()  # start, on/off and close one at a time (review 15.12.2026)
        self._closing = False
        self.machine = None     # the contract's machine {name, addresses} (rig_contract.read_machine)

    # --- the relay -------------------------------------------------------------------------------

    @staticmethod
    def _peer(conn):
        addr = getattr(conn, "remote_address", None)
        return addr[0] if addr else "?"

    def _forget(self, conn):
        self.clients.discard(conn)
        self._locks.pop(conn, None)
        self._ignored.discard(conn)
        self.lights.pop(conn, None)
        return self.joined.pop(conn, None)

    async def _send_one(self, conn, texts):
        if conn not in self.clients:   # dropped after a send_all built its target list
            return
        lock = self._locks.setdefault(conn, asyncio.Lock())
        async with lock:   # one sender at a time per tally: a PVW + PGM pair never interleaves
            try:
                for text in decision.with_me2_aliases(texts):   # PP lights read the 2ME form
                    await asyncio.wait_for(conn.send(text), SEND_TIMEOUT_S)
            except Exception as exc:  # noqa: BLE001 -- one bad client never stops the others
                if conn in self.clients:
                    name = self._forget(conn)
                    LOG.warning("send to %s %s failed (%s): dropped", self._peer(conn), name or "(no JOIN)", exc)
                try:
                    await conn.close()
                except Exception as close_exc:  # noqa: BLE001 -- the connection is already broken
                    LOG.debug("closing %s after a failed send: %s", self._peer(conn), close_exc)

    async def send_all(self, texts, exclude=None):
        if not texts:
            return
        targets = [c for c in list(self.clients) if c is not exclude]
        if targets:
            await asyncio.gather(*(self._send_one(c, texts) for c in targets))

    def _state_texts(self):
        """The whole state for a NEW client (it has no stored program yet): + TALLY-TRS mid-fade."""
        texts = decision.full_messages(self.state or (0, 0))
        return texts + ["TALLY-TRS"] if self.in_transition else texts

    def _resend_texts(self):
        """The periodic resend. Mid-fade: TALLY-PVW + TALLY-TRS only -- the firmware shifts its stored
        program into trs on EVERY TALLY-PGM, so resending it would drop the outgoing camera's red."""
        if self.in_transition:
            return [f"TALLY-PVW {(self.state or (0, 0))[1]}", "TALLY-TRS"]
        return decision.full_messages(self.state or (0, 0))

    def _learn_letter(self, letter, mac):
        """The light `mac` has `letter`: keep it. A letter another light has stays with that one."""
        owner = self.letters.get(letter)
        if owner == mac:
            return
        if owner is not None:
            LOG.warning("letter %s is on two lights: %s and %s", letter, owner, mac)
            return
        self.letters = {k: v for k, v in self.letters.items() if v != mac} | {letter: mac}
        LOG.info("light %s has the letter %s", mac, letter)
        if self.letters_path:
            save_json_table(self.letters_path, self.letters, "tally letters")

    async def _on_light_letter(self, conn, text):
        """A cambox reports its light; one without a letter gets a free one (tally#15)."""
        report = decision.parse_light_letter(text)
        if report is None or not decision.is_bridge(self.joined.get(conn)):
            return
        mac, letter = report
        if letter is None:
            letter = decision.letter_for(self.letters, set(self.wanted) | set(self.drivers), mac)
            if letter is None:
                LOG.warning("light %s has no letter and all 26 are taken", mac)
                return
            LOG.info("light %s on %s has no letter: it gets %s", mac, self.joined[conn], letter)
            await self._send_one(conn, [f"SET-LETTER {mac} {letter}"])
        self._learn_letter(letter, mac)

    async def handler(self, conn):
        peer = self._peer(conn)
        self.clients.add(conn)
        await self._send_one(conn, self._state_texts())
        try:
            async for raw in conn:
                if not isinstance(raw, str):
                    continue
                text = raw.strip()
                command = text.split(" ", 1)[0]
                if command == "LINK":
                    # tally#1 + tally#2 (v12): the light's own RSSI / chip temperature for /api/status; for
                    # this service only, never relayed to the other lights
                    if conn in self.lights:
                        self.lights[conn].update(decision.parse_link(text))
                    continue
                if command == "LIGHT-LETTER":
                    await self._on_light_letter(conn, text)
                    continue
                if command not in RELAY_COMMANDS:
                    if text and conn not in self._ignored:
                        self._ignored.add(conn)
                        LOG.info("client %s sent a non-tally text, not relayed (logged once): %.40r", peer, text)
                    continue
                if command == "SET-ID-OF":
                    wish = decision.parse_set_id_of(text)
                    if wish:
                        self.wanted[wish[0]] = wish[1]
                        if self.wanted_path:
                            save_wanted(self.wanted_path, self.wanted)
                        LOG.info("WANT light %s -> camera %d (from %s); sent to a light with that letter when it joins",
                                 wish[0], wish[1], peer)
                if command == "JOIN":
                    host, fields = decision.parse_join(text)
                    name = clean_name(host)
                    self.joined[conn] = name
                    now = time.monotonic()
                    self.join_times[name] = [t for t in self.join_times.get(name, ())
                                             if now - t <= decision.FLAP_WINDOW_S] + [now]
                    extra = "".join(f" {k}={fields[k]}" for k in ("id", "src", "fw", "board", "letter") if k in fields)
                    text = f"JOIN {name}{extra}"
                    LOG.info("JOIN %s%s %s", name, extra, peer)
                    if decision.is_bridge(name):
                        self.lights.pop(conn, None)
                    else:
                        # a JOIN again (after SET-ID) keeps the light's last LINK report (tally#1/#2)
                        kept = {k: v for k, v in self.lights.get(conn, {}).items() if k in ("rssi_dbm", "temp_c")}
                        self.lights[conn] = {"name": name, "ip": peer, **kept,
                                             "id": fields.get("id") or decision.lamp_id(name),
                                             "src": fields.get("src"), "fw": fields.get("fw")}
                        if "board" in fields:  # v4 (issue 1587); a v3 light is an ESP8266
                            self.lights[conn]["board"] = fields["board"]
                        if "letter" in fields:  # v5 (issue 1587): the light's own letter
                            self.lights[conn]["letter"] = fields["letter"]
                            if decision.mac_of_join(name):
                                self._learn_letter(fields["letter"], decision.mac_of_join(name))
                        self._ota_confirm(name, peer, fields.get("fw"))
                    self._check_duplicates()
                    driver = decision.driver_of(fields)
                    if driver and not decision.is_bridge(name) and self.drivers.get(fields["letter"]) != driver:
                        LOG.info("light %s is driven by %s now (was %s)", fields["letter"], driver,
                                 self.drivers.get(fields["letter"]) or "unknown")
                        self.drivers[fields["letter"]] = driver
                        if self.drivers_path:
                            save_json_table(self.drivers_path, self.drivers, "tally drivers")
                    owed = decision.wanted_text(self.wanted, fields)
                    if owed and not decision.is_bridge(name):
                        LOG.info("%s -> %s %s (it joined with id=%s)", owed, name, peer, fields.get("id"))
                        await self._send_one(conn, [owed])
                await self.send_all([text], exclude=conn)
        except Exception as exc:  # noqa: BLE001 -- a broken (or oversized-frame) client is just gone
            LOG.info("client %s read error: %s", peer, exc)
        finally:
            name = self._forget(conn)
            LOG.info("LEAVE %s %s", name or "(no JOIN)", peer)
            self._check_duplicates()

    def _check_duplicates(self):
        dups = decision.duplicate_ids(self.lights.values())
        if dups != self.dups:
            for n, names in sorted(dups.items()):
                LOG.warning("DUPLICATE tally id %d on %s: those lights show the same camera", n, ", ".join(names))
            if not dups:
                LOG.info("no duplicate tally ids any more")
            self.dups = dups

    def state_json(self):
        pgm, pvw = self.state or (0, 0)
        return {
            "pgm": pgm,
            "pvw": pvw,
            "program_scene": self.program,
            "preview_scene": self.preview,
            "studio_mode": self.studio,
            "source": self.source,
            "obs_connected": self.obs_connected,
            "camera_inputs": len(self.cameras),
            "tallies": sorted(f"{self._peer(c)} {n}" for c, n in self.joined.items()),
            "lights": sorted(self.lights.values(), key=lambda lt: (lt["name"], lt["ip"])),
            "duplicate_ids": {str(n): names for n, names in sorted(self.dups.items())},
            "wanted": dict(sorted(self.wanted.items())),
            "firmware": read_target(self.firmware_dir)[0],
        }

    def status_json(self):
        """The rig-service `/api/status` (issue 1579, airuleset rules/av-rig-services.md)."""
        pgm, pvw = self.state or (0, 0)
        lamps = []
        for c, n in self.joined.items():
            light = self.lights.get(c, {})
            lamps.append({"name": n, "ip": self._peer(c), "joins": self.join_times.get(n, []),
                          **{k: light[k] for k in ("letter", "src", "board", "fw", "rssi_dbm", "temp_c")
                             if k in light}})
        return decision.status_json("strih-tally", _version(), self.run_id, self.obs_connected, pgm, pvw,
                                    self.program, self.preview, lamps, time.monotonic(), wanted=self.wanted,
                                    drivers=self.drivers, source=self.source)

    def contract_status(self):
        """The contract v2 status (tally#5): status_json while on; while off the service is fine (health ok)
        and holds no lamp link."""
        if self.on:
            body = self.status_json()
        else:
            body = {"app": "strih-tally", "version": _version(), "run_id": self.run_id, "health": "ok",
                    "problems": [], "links": [], "source": self.source, "obs_connected": False,
                    "wanted": dict(sorted(self.wanted.items())), "set_number": decision.SET_NUMBER_HOW,
                    "drivers": dict(sorted(self.drivers.items()))}
        return rig_contract.stamp(body, self.machine, "on" if self.on else "off")

    def process_request(self, conn, request):
        path = request.path.split("?", 1)[0]
        if path == "/state":
            body = self.state_json()
        elif path == "/api/status":
            body = self.contract_status()
        else:
            return None
        resp = conn.respond(200, json.dumps(body) + "\n")
        del resp.headers["Content-Type"]
        resp.headers["Content-Type"] = "application/json"
        return resp

    # --- the OBS client --------------------------------------------------------------------------

    async def _read_tree(self, obs):
        tree = {}
        scenes = [s.get("sceneName") for s in (await obs.request("GetSceneList")).get("scenes", [])]
        groups = []
        for scene in scenes:
            resp = await obs.request("GetSceneItemList", {"sceneName": scene})
            tree[scene] = _items(resp)
            groups += [it["name"] for it in tree[scene] if it["kind"] == "group"]
        for group in groups:
            if group not in tree:
                tree[group] = _items(await obs.request("GetGroupSceneItemList", {"sceneName": group}))
        cameras = {}
        for inp in (await obs.request("GetInputList")).get("inputs", []):
            kind = inp.get("unversionedInputKind") or inp.get("inputKind")
            if kind not in (NDI_INPUT_KIND, decision.JXS_INPUT_KIND):
                continue
            name = inp.get("inputName")
            settings = (await obs.request("GetInputSettings", {"inputName": name})).get("inputSettings", {})
            cam = decision.camera_of_input(kind, settings)
            if cam:
                cameras[name] = cam
        if len(cameras) != len(self.cameras):
            LOG.info("%d camera input(s) mapped by their NDI source name", len(cameras))
        self.tree, self.cameras = tree, cameras

    async def refresh(self, obs, tree, full=False):
        """Re-read OBS and send the change (TALLY-TRS after it during a transition); `full` sends the
        whole state. Returns whether anything was sent."""
        studio = bool((await obs.request("GetStudioModeEnabled")).get("studioModeEnabled"))
        program = _scene_name(await obs.request("GetCurrentProgramScene"), "currentProgramSceneName")
        preview = None
        if studio:
            try:
                preview = _scene_name(await obs.request("GetCurrentPreviewScene"), "currentPreviewSceneName")
            except ObsRequestError as exc:
                LOG.info("no preview scene (%s)", exc)
        if tree:
            await self._read_tree(obs)
        self.studio, self.program, self.preview = studio, program, preview
        return await self._take_state(decision.state_of(program, preview, studio, self.tree, self.cameras), full)

    async def _take_state(self, new, full=False):
        """The source says who is lit: keep it and send the change (see refresh)."""
        program, preview = self.program, self.preview
        old = self.state
        changed = decision.messages(old, new)
        self.state = new
        self.obs_connected = True
        self.last_obs_ok = time.monotonic()
        self.gray_sent = False
        if changed:
            a = old or (0, 0)
            LOG.info("pgm %d->%d pvw %d->%d (program=%s preview=%s)", a[0], new[0], a[1], new[1], program, preview)
        out = self._state_texts() if full else changed
        if out and self.in_transition and not full:
            out = out + ["TALLY-TRS"]
        await self.send_all(out)
        return bool(out)

    async def _handle_batch(self, obs, batch):
        pending = None   # None | "light" | "tree": one re-read for a run of state events

        async def flush():
            nonlocal pending
            if pending:
                await self.refresh(obs, tree=(pending == "tree"))
                pending = None

        for ev in batch:
            kind = ev.get("eventType")
            if kind == TRANSITION_START:
                await flush()
                self.in_transition = True
                self.transition_since = time.monotonic()
                LOG.info("transition started (%s)", (ev.get("eventData") or {}).get("transitionName"))
                if not await self.refresh(obs, tree=False):
                    await self.send_all(["TALLY-TRS"])
            elif kind in TRANSITION_ENDS:
                await flush()
                if self.in_transition:
                    self.in_transition = False
                    LOG.info("transition ended (%s): full state resent", kind)
                    await self.refresh(obs, tree=False, full=True)
            elif kind in TREE_EVENTS:
                pending = "tree"
            elif kind in LIGHT_EVENTS and pending is None:
                pending = "light"
        await flush()

    async def obs_loop(self):
        failing = False
        while True:
            try:
                async with connect(self.obs_url, max_size=None, open_timeout=REQUEST_TIMEOUT_S,
                                   ping_interval=OBS_PING_S, ping_timeout=OBS_PING_S) as ws:
                    self._obs_ws = ws
                    obs = ObsSession(ws)
                    await obs.identify()
                    self.in_transition = False
                    await self.refresh(obs, tree=True)
                    LOG.info("OBS connected: %s (studio=%s program=%s preview=%s, %d camera input(s))",
                             self.obs_url, self.studio, self.program, self.preview, len(self.cameras))
                    failing = False
                    while True:
                        await self._handle_batch(obs, await obs.next_batch())
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- OBS down / restarting: retry
                was = self.obs_connected
                self.obs_connected = False
                self.in_transition = False
                if was or not failing:
                    LOG.warning("OBS disconnected: %s: %s (retrying every %ss)", self.obs_url,
                                exc or type(exc).__name__, self.retry_s)
                failing = True
            finally:
                self._obs_ws = None
            await asyncio.sleep(self.retry_s)

    # --- vswitcher instead of OBS (tally#14) -------------------------------------------------------

    async def _vswitcher_state(self, state, full=False):
        """One whole vswitcher state -> the lights. A fade that begins sends TALLY-TRS, its end the full state."""
        names = {s["id"]: s for s in state.get("sources", [])}
        self.cameras = {i: i for i, s in names.items() if s.get("kind") == "camera"}
        self.studio = True   # vswitcher always has a preview
        self.program, self.preview = (names.get(state.get(k), {}).get("name") or state.get(k)
                                      for k in ("program", "preview"))
        fading = bool((state.get("transition") or {}).get("active"))
        began, ended = fading and not self.in_transition, self.in_transition and not fading
        self.in_transition = fading
        if began:
            self.transition_since = time.monotonic()
            LOG.info("fade started")
        if ended:
            LOG.info("fade ended: full state resent")
        if not await self._take_state(decision.vswitcher_state(state), full or ended) and began:
            await self.send_all(["TALLY-TRS"])

    async def _follow_vswitcher(self, ws):
        """Read one connection until it dies; the first message is the whole state."""
        await ws.send(json.dumps({"type": "hello", "client": "strih-tally"}))
        state = None
        while True:
            try:
                msg = json.loads(await asyncio.wait_for(ws.recv(), VSWITCHER_SILENT_S))
            except TimeoutError as exc:
                raise ConnectionError(f"no word for {VSWITCHER_SILENT_S:g} s") from exc
            kind = msg.get("type")
            if kind == "state":
                first, state = state is None, msg["state"]
                await self._vswitcher_state(state, full=first)
                if first:
                    LOG.info("vswitcher connected: %s (version %s, program=%s preview=%s, %d camera(s))",
                             self.vswitcher_url, state.get("version"), self.program, self.preview, len(self.cameras))
            elif kind == "change" and state is not None:
                gap = msg["rev"] != state["rev"] + 1
                state = {**state, **msg["set"], "rev": msg["rev"]}
                if gap:
                    LOG.warning("vswitcher: a change was missed before rev %s: the whole state asked for", msg["rev"])
                    await ws.send(json.dumps({"type": "state"}))
                await self._vswitcher_state(state)

    async def vswitcher_loop(self):
        failing = False
        while True:
            try:
                async with connect(self.vswitcher_url, max_size=None, open_timeout=REQUEST_TIMEOUT_S) as ws:
                    self._obs_ws = ws
                    self.in_transition = False
                    await self._follow_vswitcher(ws)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- vswitcher down / restarting: retry
                if self.obs_connected or not failing:
                    LOG.warning("vswitcher disconnected: %s: %s (retrying every %ss)", self.vswitcher_url,
                                exc or type(exc).__name__, self.retry_s)
                self.obs_connected = False
                self.in_transition = False
                failing = True
            finally:
                self._obs_ws = None
            await asyncio.sleep(self.retry_s)

    # --- the timers ------------------------------------------------------------------------------

    async def resend_loop(self):
        while True:
            await asyncio.sleep(self.resend_s)
            if self.state is not None:
                await self.send_all(self._resend_texts())

    async def ota_loop(self):
        while True:
            await asyncio.sleep(OTA_CHECK_S)
            self.ota_expire(time.monotonic())
            await self.ota_round(time.monotonic())

    async def ota_round(self, now):
        """One pass over the connected lights: log each verdict change, update at most one light.
        Nothing before the program/preview is known (OBS never read yet): an unknown state is never
        taken for gray."""
        if self.state is None:
            return
        target = read_target(self.firmware_dir)[0]
        pgm, pvw = self.state
        for lt in sorted(self.lights.values(), key=lambda x: x["ip"]):
            verdict, why = decision.ota_verdict(lt, target, pgm, pvw, self.ota_tried.get(lt["ip"]), now)
            board = decision.light_board(lt)
            image = ota_image(self.firmware_dir, board)
            if verdict == "go" and image is None:
                verdict, why = "never", f"the installed firmware has no {board} OTA image"
            if verdict == "go" and not self.ota_password:
                verdict, why = "never", "no OTA password in the tally-wifi credential"
            said = f"{verdict}: {why}"
            if self._ota_said.get(lt["ip"]) != said and not (verdict == "never" and why.startswith("current")):
                LOG.info("OTA %s %s (v%s): %s", lt["name"], lt["ip"], lt.get("fw"), said)
            self._ota_said[lt["ip"]] = said
            if verdict == "go":
                self.ota_tried[lt["ip"]] = now
                await self.ota_push(lt, image[0], target, image[1])
                return

    def _ota_confirm(self, name, ip, fw):
        """A light joined: its open OTA is done when it reports the pushed firmware."""
        push = self.ota_pending.get(ip)
        if push and fw is not None and fw >= push["target"]:
            del self.ota_pending[ip]
            LOG.info("OTA %s %s done: it joined with v%d", name, ip, fw)

    def _ota_back(self, ip, push, espota):
        """Whether the light already joined with the pushed firmware while espota still ran: then its lost
        last answer is no failure."""
        if self.ota_pending.get(ip) is push:
            return False
        LOG.info("OTA %s %s: %s, but the light is already back with v%s", push["name"], ip, espota, push["target"])
        return True

    def ota_expire(self, now):
        """A pushed light that did not join with the new firmware in time did not take it."""
        for ip, push in list(self.ota_pending.items()):
            if push["until"] is not None and now > push["until"]:
                del self.ota_pending[ip]
                LOG.warning("OTA %s %s FAILED: espota sent v%s, but the light did not join with it within %.0f s "
                            "(espota: %s); next try after an hour", push["name"], ip, push["target"],
                            OTA_CONFIRM_S, push["tail"])

    async def ota_push(self, light, binp, target, flasher):
        """espota.serve (the board's, from `flasher`) in a child, bounded by OTA_TIMEOUT_S; the password
        on its stdin. True = sent; whether the light took it, its next JOIN says (_ota_confirm)."""
        # registered before espota runs: the light can be back before a slow espota returns
        push = {"name": light["name"], "target": target, "until": None, "tail": ""}
        self.ota_pending[light["ip"]] = push
        sent = False
        try:
            sent = await self._ota_send(light, binp, target, flasher, push)
        finally:
            if not sent:
                self.ota_pending.pop(light["ip"], None)
        return sent

    async def _ota_send(self, light, binp, target, flasher, push):
        LOG.warning("OTA %s %s: pushing v%s %s (the light shows violet; it reboots when done)", light["name"],
                    light["ip"], target, os.path.basename(binp))
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", OTA_RUNNER, flasher, light["ip"],
            str(self.ota_port), binp, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate((self.ota_password + "\n").encode()), OTA_TIMEOUT_S)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            if self._ota_back(light["ip"], push, "no result from espota (killed)"):
                return True
            LOG.warning("OTA %s %s FAILED: no result after %.0f s (killed); next try after an hour",
                        light["name"], light["ip"], OTA_TIMEOUT_S)
            return False
        except asyncio.CancelledError:
            # tally#5: an off (or the stop) cancels the OTA loop; the push must not run on without it
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            LOG.warning("OTA %s %s stopped: strih-tally is switching off or stopping (espota killed)",
                        light["name"], light["ip"])
            raise
        tail = " | ".join(ln for ln in out.decode("utf-8", "replace").splitlines()[-3:] if ln.strip())
        if proc.returncode == 0:
            push.update(until=time.monotonic() + OTA_CONFIRM_S, tail=tail)
            if self.ota_pending.get(light["ip"]) is push:   # else it is back already
                LOG.info("OTA %s %s sent (%s): waiting for its JOIN with v%s", light["name"], light["ip"], tail,
                         target)
            return True
        if self._ota_back(light["ip"], push, f"espota rc={proc.returncode}: {tail}"):
            return True
        LOG.warning("OTA %s %s FAILED rc=%d: %s; next try after an hour", light["name"], light["ip"],
                    proc.returncode, tail)
        return False

    async def fallback_loop(self):
        while True:
            await asyncio.sleep(min(1.0, self.obs_loss_s / 3))
            now = time.monotonic()
            if self.in_transition and now - self.transition_since > TRANSITION_MAX_S:
                self.in_transition = False
                LOG.warning("no transition end event after %ss: full state resent", TRANSITION_MAX_S)
                await self.send_all(self._state_texts())
            if self.obs_connected:
                self.last_obs_ok = now
                continue
            if not self.gray_sent and now - self.last_obs_ok > self.obs_loss_s:
                self.state = (0, 0)
                self.gray_sent = True
                LOG.warning("%s lost > %ss: tally gray (TALLY-PVW 0 + TALLY-PGM 0)",
                            "vswitcher" if self.vswitcher_url else "OBS", self.obs_loss_s)
                await self.send_all(decision.full_messages(self.state))

    # --- lifecycle -------------------------------------------------------------------------------

    async def start_server(self, host, port):
        """Start the relay + the loops, unless the contract state is off (then only remember where)."""
        async with self._switching:
            self._listen = (host, port)
            if not self.on:
                LOG.info("strih-tally is OFF (contract state): the relay on :%d and the OBS client stay stopped", port)
                return None
            return await self._start()

    async def _start(self):
        host, port = self._listen
        self._server = await serve(self.handler, host, port, process_request=self.process_request,
                                   max_size=MAX_FRAME_BYTES, ping_interval=LIGHT_PING_S,
                                   ping_timeout=LIGHT_PONG_S)
        self._listen = (host, self._server.sockets[0].getsockname()[1])  # port 0 (tests): the same one after an off
        source = self.vswitcher_loop if self.vswitcher_url else self.obs_loop
        self._tasks = [asyncio.create_task(c) for c in (source(), self.resend_loop(), self.fallback_loop(),
                                                        self.ota_loop())]
        return self._server

    async def _halt(self):
        """Stop the loops and close the relay (every light disconnected)."""
        await self.stop()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def stop(self):
        for task in self._tasks:
            task.cancel()
        for result in await asyncio.gather(*self._tasks, return_exceptions=True):
            if isinstance(result, Exception):
                LOG.warning("a strih-tally loop ended with an error: %s", result)
        self._tasks = []
        if self._obs_ws is not None:
            await self._obs_ws.close()

    async def set_on(self, on):
        """The contract's switch (tally#5). Off: the loops stop, the relay closes (every light is
        disconnected), nothing is known about OBS any more. On: the relay and the loops start again."""
        async with self._switching:
            if self._closing:
                raise rig_contract.Refused("strih-tally is stopping")
            if on == self.on:
                return
            if on:
                await self._switch_on()
            else:
                await self._switch_off()

    async def _switch_on(self):
        """Start the relay + the loops; on any failure everything started is stopped again and the
        service stays off (review 15.12.2026: never "on" with no relay)."""
        if self._listen is not None:
            try:
                await self._start()
            except BaseException as exc:
                LOG.warning("ON failed: %s; strih-tally stays off", exc or type(exc).__name__)
                await self._halt()
                raise
        self.on = True
        LOG.info("ON: the relay on :%s and the OBS client started", self._listen and self._listen[1])

    async def _switch_off(self):
        self.on = False
        await self._halt()
        dropped = len(self.clients)
        for conn in list(self.clients):
            self._forget(conn)
        self._check_duplicates()
        for ip, push in self.ota_pending.items():
            LOG.warning("OTA %s %s unconfirmed: switched off before its JOIN with v%s", push["name"], ip,
                        push["target"])
        self.ota_pending.clear()
        self.state = None
        self.obs_connected = False
        self.in_transition = False
        self.gray_sent = False
        LOG.info("OFF: the relay is closed (%d client(s) disconnected), the OBS client and the OTA stopped",
                 dropped)

    async def close(self):
        """The process ends: everything that runs stops; no switch is taken any more."""
        async with self._switching:
            self._closing = True
            await self._halt()


async def _run(args):
    conf = args.conf
    if conf is None and os.environ.get("CREDENTIALS_DIRECTORY"):
        conf = os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "tally-wifi")
    state_dir = os.environ.get("STATE_DIRECTORY")   # the unit's StateDirectory=strih-tally (issue 1587)
    tally = Tally(args.obs, resend_s=args.resend_s, obs_loss_s=args.obs_loss_s, retry_s=args.retry_s,
                  firmware_dir=args.firmware_dir, ota_password=read_ota_password(conf) if conf else "",
                  wanted_path=os.path.join(state_dir, "wanted.json") if state_dir else None,
                  vswitcher_url=args.vswitcher)
    LOG.info("tally firmware %s: v%s, OTA password %s", args.firmware_dir, read_target(args.firmware_dir)[0],
             "set" if tally.ota_password else "none (no OTA updates)")
    loop = asyncio.get_running_loop()
    tally.machine = rig_contract.machine_of(args)
    switch = contract_switch(tally, loop, args)
    await tally.start_server(args.host, args.port)
    contract = contract_server(tally, loop, args, switch)
    LOG.info("strih-tally %s on %s:%d (%s %s), contract API on %s:%d", "listening" if tally.on else "OFF",
             args.host, args.port, "vswitcher" if args.vswitcher else "OBS", args.vswitcher or args.obs, args.api_host, contract.port)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    LOG.info("strih-tally stopping")
    contract.close()
    await tally.close()


SWITCH_TIMEOUT_S = 20.0


def contract_switch(tally, loop, args):
    """The contract's Switch (tally#5): the kept state decides whether the relay starts; a change runs
    set_on in the event loop. A switch that fails or times out is refused, and the service's own
    `tally.on` (what runs) stays what the status reports."""
    def apply(state):
        fut = asyncio.run_coroutine_threadsafe(tally.set_on(state == "on"), loop)
        try:
            fut.result(SWITCH_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 -- a failed switch is refused, with its reason
            fut.cancel()
            LOG.warning("switching %s failed: %s", state, exc or type(exc).__name__)
            raise rig_contract.Refused(f"switching {state} failed: {exc or type(exc).__name__}") from exc
        if tally.on != (state == "on"):
            raise rig_contract.Refused(f"strih-tally did not switch {state}")

    switch = rig_contract.Switch(rig_contract.StateFile(rig_contract.state_path(args)), apply)
    tally.on = switch.state == "on"
    LOG.info("contract state %s (%s)", switch.state, switch.file.path or "not kept: no StateDirectory")
    return switch


def contract_server(tally, loop, args, switch):
    """The contract API thread: it reads the status in the event loop (started after the relay)."""
    async def read():
        return tally.contract_status()

    return rig_contract.ContractServer(
        args.api_host, args.api_port,
        lambda: asyncio.run_coroutine_threadsafe(read(), loop).result(SWITCH_TIMEOUT_S), switch).start()


def start_contract(tally, loop, args):
    """Both halves at once (tests; _run starts the server after the relay)."""
    return contract_server(tally, loop, args, contract_switch(tally, loop, args))


def main(argv=None):
    p = argparse.ArgumentParser(description="Camera tally relay + strih OBS client (issue 1417)")
    p.add_argument("--port", type=int, default=9240)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--obs", default="ws://127.0.0.1:4455")
    p.add_argument("--vswitcher", metavar="WS_URL", help="follow vswitcher's API v1 instead of OBS, e.g. "
                   "ws://127.0.0.1:8780/api/v1/ws (tally#14)")
    p.add_argument("--resend-s", type=float, default=10.0)
    p.add_argument("--obs-loss-s", type=float, default=10.0)
    p.add_argument("--retry-s", type=float, default=2.0)
    p.add_argument("--firmware-dir", default=FIRMWARE_DIR)
    p.add_argument("--conf", help="the OTA= file (default: the systemd credential tally-wifi)")
    rig_contract.add_arguments(p)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    quiet_state_reads()
    asyncio.run(_run(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

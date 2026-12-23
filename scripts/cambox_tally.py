#!/usr/bin/env python3
"""cambox-tally: drive a camera's tally light over the cambox's USB (issue 1578, owner 8.12.2026).

The light (tally/esp/WsTally) takes the WebSocket's text frames on its USB serial port too; a line
within 5 s makes USB its active source and its WiFi WebSocket the fallback. This service is a
WebSocket client of the venue's strih-tally relay (`tally.lan:9240`, path `/`, the same relay the
lights' WiFi uses), joins as `cam<N>-usb` and writes every tally frame to the light as one line,
plus `PING` every second while the relay is connected. Relay down = no PING = the light falls
back to its own WiFi after 5 s. The relay and its protocol are unchanged.

Stdlib only (the cambox has python3, no websockets / pyserial). One log line per state change.

v3 (issue 1578): on every (re)appearance the light is asked `VERSION?`. An older firmware than the
installed artifact (/usr/local/lib/camera-box/tally, FIRMWARE_VERSION) is flashed with the
artifact's own esptool.py (`write_flash 0x0` at 230400) the moment the camera is gray (never while
it shows program or preview; TEST and EVENT alike); a light that never answers is flashed at once,
on air too (recovery, tally#15); one failed flash per device per hour. `wifi=none` gets SET-WIFI, `ota=none` SET-OTA,
both from the systemd credential `tally-wifi` (never logged); SET-ID <camera number> after every
VERSION line and every 10 s.

v4 (issue 1587, owner 10.12.2026): two boards. The old ESP8266 lights sit behind a CH340 (USB id 1a86,
/dev/ttyUSB*), the new ESP32-S3 8x8 matrix lights on their native USB (Espressif, 303a, /dev/ttyACM*).
The light's own `board=` in VERSION picks the image; a light that never answers is taken by its USB id.
Each board has its image and its esptool in the artifact (BOARD_FLASH).

tally#2 (17.12.2026): a third board, the ESP32-C3 ring light, also on Espressif's USB (303a:1001, the
same id as the S3). Its VERSION says `board=esp32c3`; a silent 303a light is asked by esptool which chip
it is (`detect_board`) before its recovery flash. After a flash the light gets POST_FLASH_QUIET_S with no
line and the relay is rejoined, so the first lines it reads are the current state, not the frames queued
during the flash (cam2 + cam5, 17.12.2026: an S3 written while it booted stayed deaf on USB).

v11 lights (issue 1595, owner 13.12.2026: the rig WiFi gets a new password): VERSION carries `wififp=`,
the first 8 hex of SHA-256(ssid TAB password) of the WiFi the light stores. A light whose fingerprint
is not the one of this cambox's credential gets SET-WIFI too, not only a light with `wifi=none`; a light
without the field (v3..v10) keeps the old rule. The fingerprint never goes into the journal.

Rig-service contract v2 (tally#5, dcontroller#260): `GET /api/status` + `PUT /api/state` on :9247
(scripts/rig_contract.py, installed in /usr/local/lib/camera-box beside the firmware). `machine` from
mediabox's /etc/mediabox/machine.json (else --machine-name / --machine-address). OFF = the light's tty
closed (no device held; the light falls back to its own WiFi 5 s later), the relay left (nothing sent),
a 1 s idle wait; the API stays up and reports off. Off is kept in the unit's StateDirectory.
"""
import argparse
import base64
import fcntl
import glob
import hashlib
import logging
import os
import re
import select
import socket
import struct
import subprocess
import sys
import termios
import threading
import time

LIB_DIR = "/usr/local/lib/camera-box"  # rig_contract.py on a cambox (this script is /usr/local/sbin/cambox-tally)
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
sys.path.append(LIB_DIR)
import rig_contract  # noqa: E402 -- found beside this file (the repo) or in LIB_DIR (a cambox)

LOG = logging.getLogger("cambox-tally")

TALLY_COMMANDS = frozenset({"TALLY-PGM", "TALLY-PVW", "TALLY-TRS", "TALLY-LOCK", "SET-LUMINANCE"})
LINE_MAX = 64  # the firmware drops a longer line
PING_EVERY_S = 1.0
RETRY_S = 2.0
DRAIN_S = 1.0  # the longest wait for a light to take its last line
FRAME_MAX = 4096
CONNECT_TIMEOUT_S = 1.0  # the relay is on the venue LAN; a dead one must not stall the light's loop


def light_line(text):
    """The serial line for a relay text, or None when the light must not get it (JOIN, junk)."""
    text = text.strip()
    if not text or "\n" in text or "\r" in text:
        return None
    if text.split(" ", 1)[0] not in TALLY_COMMANDS:
        return None
    line = (text + "\n").encode("ascii", "replace")
    return line if len(line) <= LINE_MAX else None


def ws_frame(text):
    """A masked client text frame (RFC 6455 5.3: a client masks every frame)."""
    payload = text.encode()
    mask = os.urandom(4)
    head = bytes([0x81])
    n = len(payload)
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        raise ValueError("frame too long")
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def ws_parse(buf):
    """(opcode, payload, rest) of the first complete server frame in buf, or None if incomplete.
    Server frames are unmasked; FRAME_MAX bounds a frame (the relay's texts are a few bytes)."""
    if len(buf) < 2:
        return None
    opcode = buf[0] & 0x0F
    masked = buf[1] & 0x80
    n = buf[1] & 0x7F
    pos = 2
    if n == 126:
        if len(buf) < 4:
            return None
        n = struct.unpack(">H", buf[2:4])[0]
        pos = 4
    elif n == 127:
        raise ValueError("64-bit frame length from the relay")
    if n > FRAME_MAX:
        raise ValueError("frame of %d bytes from the relay" % n)
    if masked:
        pos += 4
    if len(buf) < pos + n:
        return None
    payload = buf[pos:pos + n]
    if masked:
        key = buf[pos - 4:pos]
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return opcode, payload, buf[pos + n:]


# issue 1587: the USB vendor a light sits behind -> its chip. 1a86 = the CH340 of the Wemos D1 mini
# (ESP8266); 303a = Espressif's own USB (the ESP32-S3's native USB-Serial/JTAG). A light that answers
# VERSION names its board itself; this table decides only for a silent light (the recovery flash).
LIGHT_USB_CHIPS = {"1a86": "esp8266", "303a": "esp32s3"}
DEFAULT_GLOBS = ("/dev/ttyUSB*", "/dev/ttyACM*")  # CH340 = ttyUSB, native USB (CDC ACM) = ttyACM


def usb_vendor(dev, sysfs="/sys"):
    """idVendor of the USB device a tty sits on, or None."""
    node = os.path.realpath("%s/class/tty/%s/device" % (sysfs, os.path.basename(dev)))
    for _ in range(4):  # (port ->) interface -> USB device (idVendor); stop at the first one found
        node = os.path.dirname(node)
        try:
            with open(os.path.join(node, "idVendor")) as f:
                return f.read().strip()
        except FileNotFoundError:
            continue
    return None


def light_mac(dev, sysfs="/sys"):
    """The last 6 hex of the MAC in an Espressif light's USB serial number (its JOIN name has the same), or
    None (tally#15)."""
    node = os.path.realpath("%s/class/tty/%s/device" % (sysfs, os.path.basename(os.path.realpath(dev))))
    try:
        with open(os.path.join(os.path.dirname(node), "serial")) as f:
            m = re.fullmatch(r"(?:[0-9A-F]{2}:){3}([0-9A-F]{2}):([0-9A-F]{2}):([0-9A-F]{2})", f.read().strip())
    except OSError:
        return None
    return "".join(m.groups()) if m else None


def light_chip(dev, sysfs="/sys"):
    dev = os.path.realpath(dev)  # a --device /dev/serial/by-id/... link: its tty's name
    """The chip a tty's USB vendor says (esp8266 / esp32s3), or None for any other device."""
    return LIGHT_USB_CHIPS.get(usb_vendor(dev, sysfs))


def find_light(patterns, sysfs="/sys"):
    """The light's serial device: the first tty on a CH340 (1a86) or Espressif (303a) USB device.
    patterns: one glob or a list of them, scanned in order."""
    for pattern in [patterns] if isinstance(patterns, str) else patterns:
        for dev in sorted(glob.glob(pattern)):
            if light_chip(dev, sysfs) is not None:
                return dev
    return None


def open_serial(dev):
    fd = os.open(dev, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    attrs = termios.tcgetattr(fd)
    attrs[0] = 0  # iflag
    attrs[1] = 0  # oflag
    attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # no HUPCL: closing does not reset the light
    attrs[3] = 0  # lflag
    attrs[4] = attrs[5] = termios.B115200
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    return fd


def unsent(fd):
    """Bytes the light has not taken yet; 0 for an unplugged one."""
    try:
        return struct.unpack("i", fcntl.ioctl(fd, termios.TIOCOUTQ, b"\0" * 4))[0]
    except OSError:
        return 0


def drain_serial(fd, seconds=DRAIN_S):
    """tcdrain with an end: a light that does not read would hold it forever (tally#15)."""
    end = time.monotonic() + seconds
    while unsent(fd) and time.monotonic() < end:
        time.sleep(0.02)


def close_serial(fd):
    """Close the light's tty; bytes it never took are thrown away, else the kernel waits up to 30 s for
    them (tally#15)."""
    if unsent(fd):
        try:
            termios.tcflush(fd, termios.TCOFLUSH)
        except termios.error as exc:  # unplugged right now: nothing left to throw away
            LOG.debug("tcflush: %s", exc)
    os.close(fd)


class Relay:
    def __init__(self, host, port, name):
        self.host, self.port, self.name = host, port, name
        self.sock = None
        self.buf = b""

    def connect(self):
        s = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT_S)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall(("GET / HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
                   % (self.host, self.port, key)).encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(1024)
            if not chunk:
                raise ConnectionError("relay closed during the handshake")
            resp += chunk
        head, _, rest = resp.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError("relay refused the upgrade: %r" % head.split(b"\r\n", 1)[0])
        s.settimeout(None)
        s.setblocking(False)
        self.sock, self.buf = s, rest
        self.sock.sendall(ws_frame("JOIN " + self.name))

    def close(self):
        if self.sock is not None:
            self.sock.close()
        self.sock, self.buf = None, b""

    def texts(self):
        """Read what arrived; return the complete text frames. Raises ConnectionError when closed."""
        try:
            data = self.sock.recv(8192)
        except BlockingIOError:
            data = None
        if data == b"":
            raise ConnectionError("relay closed the connection")
        if data:
            self.buf += data
        out = []
        while True:
            parsed = ws_parse(self.buf)
            if parsed is None:
                break
            opcode, payload, self.buf = parsed
            if opcode == 0x1:
                out.append(payload.decode(errors="replace"))
            elif opcode == 0x8:
                raise ConnectionError("relay sent close")
            elif opcode == 0x9:  # ping -> pong (masked, same payload)
                mask = os.urandom(4)
                self.sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + mask
                                  + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
        return out


# `VERSION <n>` then key=value fields. v2: wifi id; v3: + src ota; v4 (issue 1587): + board. An unknown
# field is ignored, so a later firmware that adds one is never read as a silent light (a recovery flash).
VERSION_RE = re.compile(r"^VERSION ([0-9]+)((?: [a-z]+=[^ ]*)*) *$")
CAM_RE = re.compile(r"^cam(\d+)$", re.I)
VERSION_ASK_EVERY_S = 2.0
VERSION_WAIT_S = 8.0       # no VERSION answer by then = a broken / v1 light: recovery flash
SET_ID_EVERY_S = 10.0
LETTER_ASK_EVERY_S = 30.0  # a light without a letter: how often the relay is asked for one (tally#15)
SET_SECRET_EVERY_S = 60.0  # a SET-WIFI / SET-OTA the light did not take is re-sent at most once a minute
FLASH_FAIL_HOLD_S = 3600.0  # one failed flash per device per hour, never a tight retry loop
FLASH_TIMEOUT_S = 180.0
FLASH_BAUD = "230400"


def wifi_fingerprint(ssid, password):
    """issue 1595: the light's `wififp=` for a WiFi -- the first 8 hex of SHA-256 over the bytes
    `ssid TAB password` (UTF-8, the bytes SET-WIFI sends; tally/esp/WsTally/tally_wifi_fp.h computes the
    same on the light). Never the password itself, and never logged: it is a fast check of it."""
    return hashlib.sha256(("%s\t%s" % (ssid, password)).encode()).hexdigest()[:8]


def parse_version(line):
    """The light's `VERSION <n> wifi=.. id=.. [src=..] [ota=..] [board=..]` answer as a dict, else None.
    src: usb / dip / nvs / none (default dip); board: default esp8266 (every v2 / v3 light is one);
    wififp (v11, issue 1595): the stored WiFi's fingerprint, None when absent, '-' or malformed."""
    m = VERSION_RE.match(line.strip())
    if not m:
        return None
    f = dict(w.split("=", 1) for w in m.group(2).split())
    if f.get("wifi") not in ("set", "none") or not re.fullmatch(r"[0-9]+", f.get("id", "")):
        return None
    board = f.get("board", "")
    letter = f.get("letter", "")
    wififp = f.get("wififp", "")
    return {"fw": int(m.group(1)), "wifi": f["wifi"], "id": int(f["id"]),
            "src": f.get("src") or "dip", "ota": "set" if f.get("ota") == "set" else "none",
            "board": board if re.fullmatch(r"[a-z0-9]{1,16}", board) else "esp8266",
            # v5 (issue 1587): the light's own letter, A-Z; '-' or absent = none
            "letter": letter if re.fullmatch(r"[ABCDEFGHIJKLMNOPQRSTUVWXYZ]", letter) else None,
            "wififp": wififp if re.fullmatch(r"[0123456789abcdef]{8}", wififp) else None}


def camera_id(hostname):
    """The camera number of a cambox hostname (cam3 -> 3), else None."""
    m = CAM_RE.match(hostname.strip())
    return int(m.group(1)) if m else None


def read_conf(path):
    """SSID / PASSWORD / OTA from the tally-wifi credential (key=value lines); {} when unreadable."""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f.read().splitlines():
                k, sep, v = line.partition("=")
                if sep and k in ("SSID", "PASSWORD", "OTA") and v:
                    out[k] = v
    except OSError:
        return {}
    return out


# issue 1587: per board, the image the cambox writes at 0x0 and the esptool it writes it with.
BOARD_FLASH = {
    "esp8266": {"image": "tally-firmware.bin", "esptool": ("flasher", "esptool.py")},
    "esp32s3": {"image": "tally-firmware-esp32s3.bin", "esptool": ("flasher", "esp32s3", "esptool.py")},
    # tally#2: esptool 4.14 (flasher/esp32s3) writes the C3 too
    "esp32c3": {"image": "tally-firmware-esp32c3.bin", "esptool": ("flasher", "esp32s3", "esptool.py")},
}
# How esptool leaves each chip after a flash. A C3 left with hard_reset stays in its download mode
# (17.12.2026, cam6/cam7); its RTC watchdog reset starts the new firmware.
AFTER_FLASH = {"esp32c3": "watchdog_reset"}
POST_FLASH_QUIET_S = 3.0
DETECT_TIMEOUT_S = 30.0



def board_image(fwdir, board):
    """The installed USB image for a board (path), or None when the artifact has no image or no
    esptool for it."""
    spec = BOARD_FLASH.get(board)
    if spec is None:
        return None
    binp = os.path.join(fwdir, spec["image"])
    if not (os.path.isfile(binp) and os.path.getsize(binp) > 0
            and os.path.isfile(os.path.join(fwdir, *spec["esptool"]))):
        return None
    return binp


def read_target(fwdir):
    """(FIRMWARE_VERSION, bin path) of the installed firmware, or (None, None) when it is not there."""
    try:
        with open(os.path.join(fwdir, "FIRMWARE_VERSION"), encoding="ascii") as f:
            ver = int(f.read().strip())
    except (OSError, ValueError):
        return None, None
    binp = os.path.join(fwdir, "tally-firmware.bin")
    flasher = os.path.join(fwdir, "flasher", "esptool.py")
    if not (os.path.isfile(binp) and os.path.getsize(binp) > 0 and os.path.isfile(flasher)):
        return None, None
    return ver, binp


class Keeper:
    """Pure: what the service sends to / does with the light on its USB, given what it saw.

    Rules (issue 1578, owner 8.12.2026, power is cut at events): a flash never STARTS while this
    camera is on air (the relay's program or preview = this camera's id), nor while that is UNKNOWN
    (no TALLY frame since the relay connected: at service start, a relay down); it starts the moment
    the light is gray. Updates run in TEST and EVENT alike. A light that never answers VERSION? (a
    blank or half-flashed light) is flashed at once, on air too (recovery, tally#15); one failed flash per device per hour.
    """

    def __init__(self, cam_id, target, conf, images=None):
        self.cam_id, self.target, self.conf = cam_id, target, conf
        self.images = images     # boards the artifact can flash (BOARD_FLASH keys); None = not restricted
        self.chip = "esp8266"    # what the light's USB vendor says (find_light); its VERSION board wins
        self.pgm = self.pvw = 0
        self.tally_known = False  # a TALLY-PGM/PVW frame arrived since the relay (re)connected
        self.fail_at = {}        # device -> monotonic time of its last failed flash
        self.flash_pending_check = None  # the version a just-finished flash must show (kept over a reopen)
        # issue 1587: the letter a light reported before this cambox flashed it (the S3's merged image
        # clears its NVS); sent back once the updated light reports none
        self.carry_letter = None
        self.mac = None          # the last 6 of its MAC, from its USB serial (tally#15)
        self.reported = self.reported_at = None  # its last (mac, letter) told to the relay
        self.reset(0.0)

    def reset(self, now, chip=None, mac=None):
        """A (re)opened light: nothing known about it yet (chip: its USB vendor's, when known)."""
        if chip is not None:
            self.chip, self.mac = chip, mac
        self.opened_at = now
        self.id_at = None
        self.wifi_at = self.ota_at = None
        self.reask()

    def reask(self):
        """Forget the light's VERSION and ask again (after a SET-WIFI / SET-OTA changed it); the
        recovery wait starts over from the next VERSION? actually sent."""
        self.info = None
        self.asked_at = None
        self.first_ask = None

    def board(self):
        """The light's board: what its VERSION says, else what its USB vendor says (a silent light)."""
        return self.info["board"] if self.info and self.info.get("board") else self.chip

    def on_air(self):
        return self.cam_id is not None and self.cam_id in (self.pgm, self.pvw)

    def wifi_state(self):
        """issue 1595: what the light holds against this cambox's credential, in words for the journal
        (one line per change), or None before its VERSION or without a credential."""
        if self.info is None or not self.conf.get("SSID"):
            return None
        if self.info["wifi"] == "none":
            return "no WiFi"
        if self.info.get("wififp") is None:
            return "a WiFi it cannot fingerprint (firmware v%d)" % self.info["fw"]
        if self.info["wififp"] == wifi_fingerprint(self.conf["SSID"], self.conf.get("PASSWORD", "")):
            return "the credential's WiFi"
        return "another WiFi than the credential's"

    def wifi_wanted(self):
        """The light needs SET-WIFI: it holds none, or (v11, issue 1595) another WiFi than the
        credential's. A light that cannot say which WiFi it holds is left on it, as before v11."""
        return self.wifi_state() in ("no WiFi", "another WiFi than the credential's")

    def letter_report(self, now):
        """What to tell the relay about this light's letter now (tally#15), or None. Only the S3 matrix can show
        one. A light without a letter asks again until it has one."""
        if (self.mac is None or self.info is None or self.info["board"] != "esp32s3" or self.info["fw"] < 5
                or self.carry_letter is not None):
            return None
        letter = self.info.get("letter")
        if self.reported == (self.mac, letter) and (letter or now - self.reported_at < LETTER_ASK_EVERY_S):
            return None
        self.reported, self.reported_at = (self.mac, letter), now
        return "LIGHT-LETTER %s %s" % (self.mac, letter or "-")

    def on_relay(self, text):
        cmd, _, arg = text.strip().partition(" ")
        if cmd == "SET-LETTER":  # the relay's answer to letter_report; `lines` sends it to a light without one
            m = re.fullmatch(r"([0-9A-F]{6}) ([A-Z])", arg)
            if m and m.group(1) == self.mac:
                self.carry_letter = m.group(2)
            return
        if cmd in ("TALLY-PGM", "TALLY-PVW"):
            try:
                n = int(arg)
            except ValueError:
                return
            if cmd == "TALLY-PGM":
                self.pgm = n
            else:
                self.pvw = n
            self.tally_known = True

    def relay_lost(self):
        """No relay = what the light shows (it falls back to its WiFi) is unknown: no flash starts."""
        self.pgm = self.pvw = 0
        self.tally_known = False
        self.reported = None

    def on_version(self, info):
        """A VERSION line (an answer, or a light that just rebooted / changed its id). Returns
        "flash-failed" when a just-flashed light still runs another version."""
        self.info = info
        verdict = None
        if self.flash_pending_check is not None:
            if info["fw"] != self.flash_pending_check:
                verdict = "flash-failed"
            self.flash_pending_check = None
        self.id_at = None  # a rebooted light lost its RAM id: send it at once
        return verdict

    def flash_reason(self, now, dev):
        """Why the light needs a flash now (str), or None."""
        if self.target is None:
            return None
        if self.info is None:
            if self.first_ask is not None and now - self.first_ask >= VERSION_WAIT_S:
                if self.flash_pending_check is not None:  # flashed, and now silent: that flash failed
                    self.fail_at[dev] = now
                    self.flash_pending_check = None
                return "recovery: no VERSION answer in %.0f s (a broken or v1 light)" % VERSION_WAIT_S
            return None
        if self.info["fw"] < self.target:
            return "update v%d -> v%d" % (self.info["fw"], self.target)
        return None

    def flash_blocked(self, dev, now):
        """Why a needed flash must wait (str), or None."""
        if self.images is not None and self.board() not in self.images:
            return "the installed firmware has no %s image: the light is left as it is" % self.board()
        if not self.tally_known:
            return "the tally state is unknown (no TALLY frame from the relay yet): the flash waits for gray"
        if self.info is not None and self.on_air():  # a silent light shows nothing (owner, 23.12.2026, tally#15)
            return "camera %d is on air (pgm=%d pvw=%d): the flash waits for gray" % (self.cam_id, self.pgm, self.pvw)
        last = self.fail_at.get(dev)
        if last is not None and now - last < FLASH_FAIL_HOLD_S:
            return "the last flash of %s failed %.0f min ago: next try after an hour" % (dev, (now - last) / 60)
        return None

    def flash_done(self, dev, ok, now):
        self.carry_letter = self.info.get("letter") if ok and self.info else None
        self.reset(now)
        if ok:
            self.flash_pending_check = self.target
        else:
            self.fail_at[dev] = now

    def flash_failed_after(self, dev, now):
        """The reflashed light came back on the wrong version."""
        self.fail_at[dev] = now

    def lines(self, now):
        """The serial lines to send now (bytes), in order."""
        out = []
        if self.info is None:
            if self.asked_at is None or now - self.asked_at >= VERSION_ASK_EVERY_S:
                out.append(b"VERSION?\n")
                self.asked_at = now
                if self.first_ask is None:
                    self.first_ask = now
            return out
        # A SET-WIFI / SET-OTA changes what VERSION reports: the light is asked again right after
        # (reask), so a stored value is never sent once more on a stale `none` or fingerprint (each
        # SET-WIFI is an EEPROM write + a WiFi reconnect). A light still reading none, or still another
        # WiFi's fingerprint (issue 1595), is retried after SET_SECRET_EVERY_S at most.
        secret = False
        if self.wifi_wanted():
            if self.wifi_at is None or now - self.wifi_at >= SET_SECRET_EVERY_S:
                out.append(("SET-WIFI %s\t%s\n" % (self.conf["SSID"], self.conf.get("PASSWORD", ""))).encode())
                self.wifi_at = now
                secret = True
        # SET-OTA once per session even when the light reports one (it cannot say WHICH: a light
        # from another box or the bench takes the venue's; an unchanged one costs no EEPROM write),
        # then again only while it still reads ota=none
        if self.info["fw"] >= 3 and self.conf.get("OTA"):
            if self.ota_at is None or (self.info["ota"] == "none" and now - self.ota_at >= SET_SECRET_EVERY_S):
                out.append(("SET-OTA %s\n" % self.conf["OTA"]).encode())
                self.ota_at = now
                secret = True
        if secret:
            self.reask()
            return out
        if self.carry_letter is not None:
            letter, self.carry_letter = self.carry_letter, None
            if self.info.get("letter") is None and self.info["fw"] >= 5:
                self.reask()
                return [b"SET-LETTER %s\n" % letter.encode()]
        if self.cam_id is not None and self.info["fw"] >= 3:
            if self.id_at is None or now - self.id_at >= SET_ID_EVERY_S:
                out.append(b"SET-ID %d\n" % self.cam_id)
                self.id_at = now
        return out


class SerialLines:
    """Complete text lines from the light's non-blocking tty."""

    def __init__(self, fd):
        self.fd, self.buf = fd, b""

    def read(self):
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return []
        if data == b"":
            raise OSError("the light's tty closed")
        self.buf += data
        *lines, self.buf = self.buf.split(b"\n")
        self.buf = self.buf[-512:]
        return [l.decode("ascii", "replace").strip("\r") for l in lines]


def light_log_line(line):
    """What of the light's own output goes to the journal: its answers and refusals, never a WiFi
    name (WIFI-SET echoes it) and never the firmware's per-second chatter."""
    if line.startswith("WIFI-SET ok"):
        return "WIFI-SET ok"
    # issue 1595: the WiFi fingerprint is a fast check of the password: the journal never gets its value
    line = re.sub(r" wififp=[^ ]*", " wififp=(hidden)", line)
    for word in ("VERSION ", "ID-SET", "OTA-SET", "WIFI-SET", "refused", "[usb] UPDATING"):
        if line.startswith(word) or word == "refused" and word in line:
            return line
    return None


def flash_cmd(fwdir, binp, dev, board="esp8266"):
    """The esptool argv writing a board's whole image at 0x0 (esp8266: the core's esptool 3.0; esp32s3:
    esptool 4.14, whose --chip check refuses another chip on that port)."""
    return [sys.executable, os.path.join(fwdir, *BOARD_FLASH[board]["esptool"]), "--chip", board,
            "--port", dev, "--baud", FLASH_BAUD, "--before", "default_reset",
            "--after", AFTER_FLASH.get(board, "hard_reset"), "write_flash", "0x0", binp]


CHIP_WORDS = {"ESP32-C3": "esp32c3", "ESP32-S3": "esp32s3"}


def detect_board(fwdir, dev):
    """tally#2: the board of a silent Espressif-USB light (S3 or C3 share 303a:1001), asked from its ROM
    with esptool 4.14 (`--chip auto chip_id`, left in its download mode for the flash), or None."""
    tool = os.path.join(fwdir, *BOARD_FLASH["esp32s3"]["esptool"])
    if not os.path.isfile(tool):
        return None
    try:
        r = subprocess.run([sys.executable, tool, "--chip", "auto", "--port", dev, "--before", "default_reset",
                            "--after", "no_reset", "chip_id"], capture_output=True, text=True,
                           timeout=DETECT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return None
    for line in (r.stdout + r.stderr).splitlines():
        if line.startswith(("Chip is ", "Detecting chip type...")):
            for word, board in CHIP_WORDS.items():
                if word in line:
                    return board
    return None


def flash(fwdir, binp, dev, board="esp8266"):
    """esptool write_flash of the whole image at 0x0; (ok, last output lines)."""
    if binp is None:  # the artifact was swapped since the light was opened
        return False, "no %s image installed under %s" % (board, fwdir)
    cmd = flash_cmd(fwdir, binp, dev, board)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=FLASH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return False, "esptool timed out after %.0f s" % FLASH_TIMEOUT_S
    tail = " | ".join((r.stdout + r.stderr).strip().splitlines()[-3:])
    return r.returncode == 0, "rc=%d %s" % (r.returncode, tail)


SWITCH_TIMEOUT_S = 15.0


class Gate:
    """The contract's on/off between the API thread and the loop (tally#5). The API asks (`request`) and
    waits until the loop has acted on it (`settle`); the loop's waits (`sleep`) end at once on a request."""

    def __init__(self, state):
        self.want = self.done = state
        self._cond = threading.Condition()

    def request(self, state, timeout=SWITCH_TIMEOUT_S):
        """Ask the loop for `state` and wait until it acted. Raises rig_contract.Refused on a timeout (the
        loop is busy, e.g. flashing the light) and takes the request back."""
        with self._cond:
            before = self.want
            self.want = state
            self._cond.notify_all()
            if not self._cond.wait_for(lambda: self.done == state, timeout):
                self.want = before
                self._cond.notify_all()
                raise rig_contract.Refused(f"the service did not take {state} within {timeout:.0f} s "
                                           "(a firmware flash runs up to 3 min): try again")

    def settle(self, state):
        with self._cond:
            if self.done != state:
                self.done = state
                self._cond.notify_all()

    def sleep(self, seconds):
        """Wait up to `seconds`, less when the state is asked to change."""
        with self._cond:
            self._cond.wait_for(lambda: self.want != self.done, seconds)


def version():
    """The deployed build: the first 12 hex of this file's sha256 (installed flat, no package version)."""
    with open(__file__, "rb") as fh:
        return "sha256:" + hashlib.sha256(fh.read()).hexdigest()[:12]


def status_body(run_id, ver, on, cam_id, dev, keeper, relay_up):
    """The contract status of this cambox's tally (tally#5), without the v2 stamp. Pure. warn = a light is on
    USB but the relay is not connected (the light runs on its WiFi meanwhile)."""
    problems = []
    links = []
    light = None
    if on and dev is not None:
        info = keeper.info or {}
        light = {"tty": dev, "board": keeper.board(),
                 **{k: info[k] for k in ("fw", "letter", "id", "src") if info.get(k) is not None}}
        if not relay_up:
            problems.append("the strih-tally relay is not connected: the light runs on its own WiFi")
        detail = ("program" if keeper.cam_id is not None and keeper.cam_id == keeper.pgm else
                  "preview" if keeper.cam_id is not None and keeper.cam_id == keeper.pvw else
                  "off" if keeper.tally_known else "unknown")
        links.append({"id": "tally-usb", "to": "cam%d" % cam_id if cam_id is not None else dev,
                      "kind": "tally", "direction": "down", "health": "warn" if problems else "ok",
                      "problems": list(problems), "detail": detail})
    return {"app": "cambox-tally", "version": ver, "run_id": run_id, "health": "warn" if problems else "ok",
            "problems": problems, "camera": cam_id, "light": light, "relay_connected": bool(on and relay_up),
            "links": links}


def run(args, gate=None, snapshot=None):
    """The loop. `gate` = the contract's on/off (Gate), `snapshot` = a callable taking the status body
    each pass (the API thread reads the last one)."""
    gate = gate or Gate("on")
    run_id = "%d-%d" % (os.getpid(), int(time.time()))
    ver = version()
    relay = Relay(args.host, args.port, args.name)
    conf = read_conf(args.conf) if args.conf else {}
    keeper = Keeper(args.id, None, conf)
    fd = reader = dev = None
    last_ping = relay_retry = 0.0
    missing_logged = False
    held = None
    wifi_logged = None  # issue 1595: the light's WiFi against the credential, one journal line per change
    deaf_logged = False  # tally#15: "does not read" is said once per opened light
    LOG.info("camera id %s, credentials %s, firmware %s", args.id if args.id is not None else "none (no SET-ID)",
             ",".join(sorted(conf)) or "none", args.firmware_dir)
    def publish(on):
        if snapshot is not None:
            snapshot(status_body(run_id, ver, on, args.id, dev if fd is not None else None, keeper,
                                 relay.sock is not None))

    while True:
        now = time.monotonic()
        publish(gate.done == "on")
        if gate.want == "off":
            if fd is not None or relay.sock is not None or gate.done != "off":
                LOG.info("OFF: %s closed, the relay left (the light falls back to its own WiFi)",
                         dev if fd is not None else "no light")
                if fd is not None:
                    close_serial(fd)
                fd = reader = None
                relay.close()
                keeper.relay_lost()
                missing_logged = False
                publish(False)  # the read-back after the change shows it
                gate.settle("off")
            gate.sleep(1.0)
            continue
        if gate.done != "on":
            LOG.info("ON: looking for the light and the relay again")
            publish(True)
            gate.settle("on")
            relay_retry = 0.0
        if fd is None:
            dev = args.device or find_light(args.glob or DEFAULT_GLOBS)
            if dev is None:
                if not missing_logged:  # one line per state change, never one per retry
                    LOG.info("no tally light on USB (%s); checking every %.0f s",
                             " ".join(args.glob or DEFAULT_GLOBS), RETRY_S * 5)
                    missing_logged = True
                gate.sleep(RETRY_S * 5)
                continue
            missing_logged = False
            try:
                fd = open_serial(dev)
                reader = SerialLines(fd)
                chip = light_chip(dev) or "esp8266"  # a --device off USB: the ESP8266, as before v4
                LOG.info("tally light on %s (USB says %s)", dev, chip)
            except OSError as exc:
                LOG.warning("cannot open %s: %s; retry", dev, exc)
                gate.sleep(RETRY_S)
                continue
            keeper.target = read_target(args.firmware_dir)[0]
            keeper.images = {b for b in BOARD_FLASH if board_image(args.firmware_dir, b)}
            keeper.reset(now, chip, light_mac(dev))
            wifi_logged = None  # a (re)opened light may be another light
            deaf_logged = False
        if relay.sock is None and now >= relay_retry:
            try:
                relay.connect()
                LOG.info("relay %s:%d connected, joined as %s", args.host, args.port, args.name)
            except OSError as exc:
                LOG.warning("relay %s:%d: %s; retry in %.0f s (the light runs on its WiFi)",
                            args.host, args.port, exc, RETRY_S)
                relay.close()
                keeper.relay_lost()
                relay_retry = now + RETRY_S
        try:
            watch = [fd] + ([relay.sock] if relay.sock is not None else [])
            ready, _, _ = select.select(watch, [], [], PING_EVERY_S / 2)
            lines = []
            # relay.buf: frames that came in the same read as the handshake (or a frame split over
            # two reads) are parsed now, not at the relay's next byte, which may never come.
            if relay.sock is not None and (relay.sock in ready or relay.buf):
                for text in relay.texts():
                    keeper.on_relay(text)
                    line = light_line(text)
                    if line is not None:
                        lines.append(line)
            if fd in ready:
                for line in reader.read():
                    info = parse_version(line)
                    if info is not None and keeper.on_version(info) == "flash-failed":
                        keeper.flash_failed_after(dev, now)
                        LOG.warning("FLASH FAILED: %s came back on v%d, not v%s", dev, info["fw"], keeper.target)
                    logged = light_log_line(line)
                    if logged:
                        LOG.info("<- light %s", logged)
                    state = keeper.wifi_state()
                    if info is not None and state is not None and state != wifi_logged:
                        LOG.info("light WiFi: %s", state)
                        wifi_logged = state
            now = time.monotonic()
            reason = keeper.flash_reason(now, dev)
            if reason:
                why = keeper.flash_blocked(dev, now)
                if why:
                    if held != why:
                        LOG.info("flash needed (%s) but %s", reason, why)
                        held = why
                else:
                    held = None
                    board = keeper.board()
                    if keeper.info is None and keeper.chip == "esp32s3":  # 303a: an S3 or a C3
                        found = detect_board(args.firmware_dir, dev)
                        LOG.info("silent Espressif light on %s: esptool says %s", dev, found or "nothing")
                        if found:
                            board = keeper.chip = found
                    LOG.warning("FLASH %s: %s, the %s image, esptool at %s baud", dev, reason, board, FLASH_BAUD)
                    try:
                        os.write(fd, b"UPDATING\n")  # violet "do not unplug"; esptool resets it next
                        drain_serial(fd)
                    except OSError as exc:  # it does not read, or it is unplugged: the flash fails below
                        LOG.warning("UPDATING to %s: %s", dev, exc)
                    close_serial(fd)
                    fd = reader = None
                    ok, detail = flash(args.firmware_dir, board_image(args.firmware_dir, board), dev, board)
                    keeper.flash_done(dev, ok, time.monotonic())
                    (LOG.info if ok else LOG.warning)("FLASH %s %s: %s", dev, "done" if ok else "FAILED", detail)
                    # the light boots in quiet; the rejoined relay sends it the state of now
                    relay.close()
                    keeper.relay_lost()
                    relay_retry = 0.0
                    gate.sleep(POST_FLASH_QUIET_S)
                    continue
            elif held is not None:
                held = None
            report = keeper.letter_report(now) if relay.sock is not None else None
            if report:
                try:
                    relay.sock.sendall(ws_frame(report))
                except OSError as exc:
                    raise ConnectionError("sending to the relay: %s" % exc) from exc
                LOG.info("-> relay %s", report)
            if relay.sock is not None and now - last_ping >= PING_EVERY_S:
                lines.append(b"PING\n")
                last_ping = now
            for line in keeper.lines(now):
                lines.append(line)
            for line in lines:
                try:
                    os.write(fd, line)
                except BlockingIOError:
                    if keeper.info is not None:
                        raise  # it answered and stopped reading: opened again below
                    # tally#15: a blank board never reads its USB, so the buffer is full. It is not unplugged:
                    # the port stays open and its silence runs on to the recovery flash.
                    if not deaf_logged:
                        LOG.warning("light %s does not read what it is sent (a blank or hung board)", dev)
                        deaf_logged = True
                    break
                word = line.split(b" ", 1)[0].strip()
                if word in (b"SET-WIFI", b"SET-OTA"):
                    LOG.info("-> light %s (from the credential, not logged)", word.decode())
                elif line not in (b"PING\n", b"VERSION?\n") and not line.startswith(b"SET-ID"):
                    LOG.info("-> light %s", line.decode().strip())
        except ConnectionError as exc:
            LOG.warning("relay lost: %s; the light falls back to its WiFi", exc)
            relay.close()
            keeper.relay_lost()
            relay_retry = time.monotonic() + RETRY_S
        except OSError as exc:
            LOG.warning("light %s lost: %s", dev, exc)
            if fd is not None:
                close_serial(fd)
            fd = reader = None


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("--host", default="tally.lan")
    p.add_argument("--port", type=int, default=9240)
    p.add_argument("--name", required=True, help="JOIN name, e.g. cam3-usb")
    p.add_argument("--device", help="the light's tty (default: the first CH340 / Espressif USB tty on --glob)")
    p.add_argument("--glob", action="append",
                   help="where to look for the light (repeatable; default %s)" % " ".join(DEFAULT_GLOBS))
    p.add_argument("--id", type=int, help="the camera number sent as SET-ID (default: from the hostname camN)")
    p.add_argument("--firmware-dir", default="/usr/local/lib/camera-box/tally",
                   help="the installed tally-firmware artifact (FIRMWARE_VERSION, the bin, flasher/)")
    p.add_argument("--conf", help="the SSID/PASSWORD/OTA file (default: the systemd credential tally-wifi)")
    rig_contract.add_arguments(p)
    args = p.parse_args(argv)
    if args.id is None:
        args.id = camera_id(socket.gethostname())
    if args.conf is None and os.environ.get("CREDENTIALS_DIRECTORY"):
        args.conf = os.path.join(os.environ["CREDENTIALS_DIRECTORY"], "tally-wifi")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    machine = rig_contract.machine_of(args)
    last = {}

    def snapshot(body):
        last["body"] = body

    switch = rig_contract.Switch(rig_contract.StateFile(rig_contract.state_path(args)), lambda st: gate.request(st))
    gate = Gate(switch.state)
    LOG.info("contract state %s (%s)", switch.state, switch.file.path or "not kept: no StateDirectory")
    if switch.state == "off":
        gate.done = "on"  # the loop's first pass closes nothing yet logs OFF once
    api = rig_contract.ContractServer(
        args.api_host, args.api_port,
        lambda: rig_contract.stamp(last.get("body") or {"app": "cambox-tally", "health": "ok", "problems": []},
                                   machine, switch.state), switch).start()
    LOG.info("contract API on %s:%d", args.api_host, api.port)
    run(args, gate, snapshot)


if __name__ == "__main__":
    main()

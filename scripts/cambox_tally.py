#!/usr/bin/env python3
"""cambox-tally: drive a camera's tally light over the cambox's USB (issue 1578, owner 8.12.2026).

The light (tally/esp/WsTally) takes the WebSocket's text frames on its USB serial port too; a line
within 5 s makes USB its active source and its WiFi WebSocket the fallback. This service is a
WebSocket client of the venue's strih-tally relay (`tally.lan:9240`, path `/`, the same relay the
lights' WiFi uses), joins as `cam<N>-usb` and writes every tally frame to the light as one line,
plus `PING` every second while the relay is connected. Relay down = no PING = the light falls
back to its own WiFi after 5 s. The relay and its protocol are unchanged.

Stdlib only (the cambox has python3, no websockets / pyserial). One log line per state change.
"""
import argparse
import base64
import glob
import logging
import os
import select
import socket
import struct
import termios
import time

LOG = logging.getLogger("cambox-tally")

TALLY_COMMANDS = frozenset({"TALLY-PGM", "TALLY-PVW", "TALLY-TRS", "TALLY-LOCK", "SET-LUMINANCE"})
LINE_MAX = 64  # the firmware drops a longer line
PING_EVERY_S = 1.0
RETRY_S = 2.0
FRAME_MAX = 4096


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


def find_light(pattern, sysfs="/sys"):
    """The light's serial device: the CH340 (USB id 1a86) the firmware runs behind."""
    for dev in sorted(glob.glob(pattern)):
        base = os.path.basename(dev)
        node = os.path.realpath("%s/class/tty/%s/device" % (sysfs, base))
        for _ in range(4):  # port -> interface -> USB device (idVendor); stop at the first one found
            node = os.path.dirname(node)
            try:
                with open(os.path.join(node, "idVendor")) as f:
                    if f.read().strip() == "1a86":
                        return dev
                    break
            except FileNotFoundError:
                continue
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


class Relay:
    def __init__(self, host, port, name):
        self.host, self.port, self.name = host, port, name
        self.sock = None
        self.buf = b""

    def connect(self):
        s = socket.create_connection((self.host, self.port), timeout=5)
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


def run(args):
    relay = Relay(args.host, args.port, args.name)
    fd = None
    dev = None
    last_ping = 0.0
    missing_logged = False
    while True:
        if fd is None:
            dev = args.device or find_light(args.glob)
            if dev is None:
                if not missing_logged:  # one line per state change, never one per retry
                    LOG.info("no tally light on USB (%s); checking every %.0f s", args.glob, RETRY_S * 5)
                    missing_logged = True
                time.sleep(RETRY_S * 5)
                continue
            missing_logged = False
            try:
                fd = open_serial(dev)
                LOG.info("tally light on %s", dev)
            except OSError as exc:
                LOG.warning("cannot open %s: %s; retry", dev, exc)
                time.sleep(RETRY_S)
                continue
        if relay.sock is None:
            try:
                relay.connect()
                LOG.info("relay %s:%d connected, joined as %s", args.host, args.port, args.name)
            except OSError as exc:
                LOG.warning("relay %s:%d: %s; retry in %.0f s (the light runs on its WiFi)",
                            args.host, args.port, exc, RETRY_S)
                relay.close()
                time.sleep(RETRY_S)
                continue
        try:
            ready, _, _ = select.select([relay.sock], [], [], PING_EVERY_S / 2)
            lines = []
            if ready:
                for text in relay.texts():
                    line = light_line(text)
                    if line is not None:
                        lines.append(line)
            now = time.monotonic()
            if now - last_ping >= PING_EVERY_S:
                lines.append(b"PING\n")
                last_ping = now
            for line in lines:
                os.write(fd, line)
                if line != b"PING\n":
                    LOG.info("-> light %s", line.decode().strip())
        except ConnectionError as exc:
            LOG.warning("relay lost: %s; the light falls back to its WiFi", exc)
            relay.close()
        except OSError as exc:
            LOG.warning("light %s lost: %s", dev, exc)
            os.close(fd)
            fd = None


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    p.add_argument("--host", default="tally.lan")
    p.add_argument("--port", type=int, default=9240)
    p.add_argument("--name", required=True, help="JOIN name, e.g. cam3-usb")
    p.add_argument("--device", help="the light's tty (default: the first CH340 on --glob)")
    p.add_argument("--glob", default="/dev/ttyUSB*")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run(args)


if __name__ == "__main__":
    main()

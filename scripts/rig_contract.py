#!/usr/bin/env python3
"""rig_contract: dcontroller's rig-service contract v2, sections 2 and 3, for the tally services (tally#5).

The contract: https://github.com/zbynekdrlik/dcontroller/blob/main/docs/rig-service-contract.md
(dcontroller#260, owner 14.12.2026). Both tally services (strih-tally, cambox-tally) use this ONE module.

  * `GET /api/status` = the service's own status + `contract: 2`, `machine: {name, addresses}` (section 2),
    `state: "on"|"off"` and `switchable: true` (section 3).
  * `PUT /api/state` `{"state": "on"|"off"}` -> 202 + the status read back after the change; 400
    `{"error"}` when refused; 409 `{"error"}` while another change runs (nothing queues). Every change
    applied is logged with its caller (section 5).
  * The machine comes from mediabox's `/etc/mediabox/machine.json` (`{name, venue, addresses}`), else from
    the service's own config (`--machine-name`, `--machine-address`); never derived from the hostname.
  * Off survives a restart and a reboot: the state is kept in the unit's StateDirectory.

Why a port of its own (9247): strih-tally's :9240 is a websockets server, and websockets 15 parses only
GET requests (http11.py: "unsupported HTTP method; expected GET"), so a PUT cannot reach it there. 9241 is
espota's host port for the strih OTA. Stdlib only: cambox-tally runs on a box without websockets.
"""
import http.server
import ipaddress
import json
import logging
import os
import threading

LOG = logging.getLogger("rig-contract")

CONTRACT = 2
RELEASE = "dev"  # the release's number, written by scripts/package-release.sh (tally#21)
STATES = ("on", "off")
DEFAULT_PORT = 9247
MACHINE_FILE = "/etc/mediabox/machine.json"
STATE_FILE_NAME = "state.json"
BODY_MAX = 4096


class Refused(Exception):
    """The service refuses a change (400 with this text)."""


class Busy(Exception):
    """Another change runs (409)."""


def rig_addresses(addresses):
    """The IPv4 addresses kept for `machine.addresses`: valid, not loopback, not link-local, each once."""
    out = []
    for a in addresses or ():
        try:
            ip = ipaddress.IPv4Address(str(a).strip())
        except ValueError:
            LOG.info("machine address %r is not an IPv4 address: left out", a)
            continue
        if ip.is_loopback or ip.is_link_local or str(ip) in out:
            continue
        out.append(str(ip))
    return out


def read_machine(path=MACHINE_FILE, name=None, addresses=()):
    """(machine, where) -- machine = {name, addresses} or None. mediabox's file wins; else the service's own
    config (`name`, `addresses`); else None (the status then carries no `machine`, contract section 7)."""
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            raw = None
        except (OSError, ValueError) as exc:
            LOG.warning("machine identity %s unreadable (%s)", path, exc)
            raw = None
        if isinstance(raw, dict) and isinstance(raw.get("name"), str) and raw["name"].strip():
            return {"name": raw["name"].strip(), "addresses": rig_addresses(raw.get("addresses"))}, path
        if raw is not None:
            LOG.warning("machine identity %s has no name: not used", path)
    if name and name.strip():
        return {"name": name.strip(), "addresses": rig_addresses(addresses)}, "the service's own config"
    return None, "none"


class StateFile:
    """The persisted on/off. No path (no StateDirectory) = on and not kept; a broken file is kept as
    `<path>.bad` and read as on."""

    def __init__(self, path):
        self.path = path

    def load(self):
        if not self.path:
            return "on"
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
        except FileNotFoundError:
            return "on"
        except (OSError, ValueError) as exc:
            return self._set_aside(f"unreadable ({exc})")
        state = raw.get("state") if isinstance(raw, dict) else None
        if state not in STATES:
            return self._set_aside("holds no on/off")
        return state

    def _set_aside(self, why):
        try:
            os.replace(self.path, self.path + ".bad")
            LOG.warning("state file %s %s: starting on, the file kept as %s.bad", self.path, why, self.path)
        except OSError as exc:
            LOG.warning("state file %s %s: starting on (not kept aside: %s)", self.path, why, exc)
        return "on"

    def save(self, state):
        """Write atomically (temp + fsync + rename). Raises OSError when it cannot."""
        if not self.path:
            raise OSError("no state directory: an off would not survive a restart")
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"state": state}, f)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


class Switch:
    """The service's on/off: the persisted state + the service's own `apply(state)` (blocking; raises
    Refused to refuse). One change at a time: a second one while the first runs is Busy (409)."""

    def __init__(self, state_file, apply):
        self.file = state_file
        self.apply = apply
        self.state = state_file.load()
        self._busy = threading.Lock()

    def set(self, state, caller):
        """Apply and persist `state`. Raises Refused (400) or Busy (409)."""
        if state not in STATES:
            raise Refused('state must be "on" or "off"')
        if not self._busy.acquire(blocking=False):
            LOG.info("state %s asked by %s: refused, another change is running", state, caller)
            raise Busy("another on/off change is running")
        try:
            before = self.state
            if state == before:
                LOG.info("state %s asked by %s: already %s", state, caller, state)
                return
            try:
                self.file.save(state)
            except OSError as exc:
                LOG.warning("state %s -> %s by %s REFUSED: cannot keep it (%s)", before, state, caller, exc)
                raise Refused(f"cannot keep the state across a restart: {exc}") from exc
            try:
                self.apply(state)
            except Refused as exc:
                self.file.save(before)
                LOG.warning("state %s -> %s by %s REFUSED: %s", before, state, caller, exc)
                raise
            self.state = state
            LOG.info("state %s -> %s by %s", before, state, caller)
        finally:
            self._busy.release()


def stamp(status, machine, state):
    """The status + the contract v2 fields."""
    out = dict(status)
    out["contract"] = CONTRACT
    if machine:
        out["machine"] = machine
    out["state"] = state
    out["switchable"] = True
    return out


class ContractServer:
    """`GET /api/status` + `PUT /api/state` on its own port, in a daemon thread. `status()` returns the
    full stamped status (called from the server thread); `switch` is a Switch."""

    def __init__(self, host, port, status, switch):
        self.status, self.switch = status, switch
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            server_version = "tally-rig-contract"

            def log_message(self, fmt, *args):  # every CHANGE is logged by Switch; reads go to debug
                LOG.debug("%s " + fmt, self.client_address[0], *args)

            def _send(self, code, body):
                data = (json.dumps(body) + "\n").encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802 -- http.server's name
                if self.path.split("?", 1)[0] != "/api/status":
                    return self._send(404, {"error": "not found"})
                return self._send(200, outer.status())

            def do_PUT(self):  # noqa: N802
                if self.path.split("?", 1)[0] != "/api/state":
                    return self._send(404, {"error": "not found"})
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                except ValueError:
                    length = -1
                if not 0 < length <= BODY_MAX:
                    return self._send(400, {"error": f"a JSON body of 1..{BODY_MAX} bytes is required"})
                try:
                    body = json.loads(self.rfile.read(length))
                except ValueError:
                    return self._send(400, {"error": "the body is not JSON"})
                state = body.get("state") if isinstance(body, dict) else None
                caller = self.client_address[0]
                agent = self.headers.get("User-Agent")
                if agent:
                    caller += " (" + "".join(ch for ch in agent if ch.isprintable())[:80] + ")"
                try:
                    outer.switch.set(state, caller)
                except Refused as exc:
                    return self._send(400, {"error": str(exc)})
                except Busy as exc:
                    return self._send(409, {"error": str(exc)})
                return self._send(202, outer.status())

        self.httpd = http.server.ThreadingHTTPServer((host, port), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="rig-contract", daemon=True)

    @property
    def port(self):
        return self.httpd.server_address[1]

    def start(self):
        self.thread.start()
        return self

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def add_arguments(p):
    """The contract's command-line options, the same on both services."""
    p.add_argument("--api-host", default="0.0.0.0")
    p.add_argument("--api-port", type=int, default=DEFAULT_PORT,
                   help=f"the rig-service contract API (GET /api/status, PUT /api/state; default {DEFAULT_PORT})")
    p.add_argument("--machine-file", default=MACHINE_FILE, help="mediabox's machine identity file")
    p.add_argument("--machine-name", help="this machine's rig name when there is no machine identity file")
    p.add_argument("--machine-address", action="append", default=[],
                   help="one of this machine's rig IPv4 addresses (repeatable), with --machine-name")
    p.add_argument("--state-file", help="the on/off file (default: state.json in the unit's StateDirectory)")


def state_path(args):
    """--state-file, else state.json in $STATE_DIRECTORY, else None (on, not kept)."""
    if args.state_file:
        return args.state_file
    d = os.environ.get("STATE_DIRECTORY")
    return os.path.join(d.split(":")[0], STATE_FILE_NAME) if d else None


def machine_of(args):
    """The machine from the args (read_machine), logged once at start."""
    machine, where = read_machine(args.machine_file, args.machine_name, args.machine_address)
    if machine:
        LOG.info("machine %s %s (from %s)", machine["name"], " ".join(machine["addresses"]) or "(no address)", where)
    else:
        LOG.warning("no machine identity (%s missing, no --machine-name): the status carries no machine",
                    args.machine_file)
    return machine

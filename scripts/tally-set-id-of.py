#!/usr/bin/env python3
"""Issue 1587 (owner 11.12.2026): move a tally light on WiFi to another camera by its letter.

    scripts/tally-set-id-of.py A 3                     # light A -> camera 3, through SNV's strih-tally
    scripts/tally-set-id-of.py --host 10.77.8.202 B 6  # the Poprad strih

The owner names a light by the letter it blinks off a cambox ("A7A7..."); this sends
`SET-ID-OF <letter> <n>` to strih-tally (ws://<host>:9240/), which relays it to every light; only the
light with that letter takes it, stores it and re-JOINs with the new number. A light its cambox drives
over USB keeps that cambox's number (the firmware refuses), so this is for lights on WiFi only.
Exit 0 sent, 1 not sent (the reason on stderr), 2 usage.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import obs_fleet_table  # noqa: E402  -- the ONE fleet list (issue 1584): a renumbered strih follows it

# strih-snv, where SNV's strih-tally listens (tally.lan on the SNV router)
DEFAULT_HOST = obs_fleet_table.fleet_host("strih-snv")
PORT = 9240


def frame(letter, camera):
    """The text strih-tally relays, or ValueError naming what is wrong."""
    letter = str(letter).strip().upper()
    if len(letter) != 1 or not ("A" <= letter <= "Z"):
        raise ValueError(f"the letter must be one of A-Z, not {letter!r}")
    if not str(camera).isdigit() or not 1 <= int(camera) <= 99:
        raise ValueError(f"the camera must be a number 1-99, not {camera!r}")
    return f"SET-ID-OF {letter} {int(camera)}"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("letter")
    ap.add_argument("camera")
    ap.add_argument("--host", default=DEFAULT_HOST)
    args = ap.parse_args(argv)
    if not args.host:
        print("tally-set-id-of: strih-snv is not in the fleet table; pass --host", file=sys.stderr)
        return 2
    try:
        text = frame(args.letter, args.camera)
    except ValueError as exc:
        print(f"tally-set-id-of: {exc}", file=sys.stderr)
        return 2
    try:
        from websocket import create_connection  # python3-websocket (the OBS tools' client)
        ws = create_connection(f"ws://{args.host}:{PORT}/", timeout=5)
        try:
            ws.send(text)
        finally:
            ws.close()
    except Exception as exc:  # noqa: BLE001 -- any failure to reach strih-tally is reported, not hidden
        print(f"tally-set-id-of: could not send to ws://{args.host}:{PORT}/: {exc}", file=sys.stderr)
        return 1
    print(f"sent '{text}' to ws://{args.host}:{PORT}/ (the light re-JOINs with the new number)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Issue 1578 (11.12.2026): the strih-tally journal on strih-snv held 41 387 `connection rejected (200 OK)`
lines in 3 h. websockets logs every plain HTTP answer of `process_request` at INFO on the
`websockets.server` logger, and strih-snv's bkshading service reads `GET /state` about three times a
second for its panel tally. The flood buries the lights' JOIN / LEAVE lines this ticket is debugged
from, and costs a journal write per read on a production box. A successful `/state` read (200) is
dropped; every other websockets line (a real refusal, a connection open / close) stays."""

import ast
import logging
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
import strih_tally


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def _emit_through_websockets_logger():
    log = logging.getLogger("websockets.server")
    cap = _Capture()
    log.addHandler(cap)
    old = log.level
    log.setLevel(logging.INFO)
    try:
        log.info("connection rejected (%d %s)", 200, "OK")
        log.info("connection rejected (%d %s)", 403, "Forbidden")
        log.info("connection open")
        log.info("connection closed")
    finally:
        log.removeHandler(cap)
        log.setLevel(old)
    return cap.lines


def test_a_successful_state_read_is_not_logged_but_everything_else_is():
    strih_tally.quiet_state_reads()
    lines = _emit_through_websockets_logger()
    assert "connection rejected (200 OK)" not in lines
    assert lines == ["connection rejected (403 Forbidden)", "connection open", "connection closed"]


def test_installing_twice_adds_one_filter():
    strih_tally.quiet_state_reads()
    strih_tally.quiet_state_reads()
    filters = [f for f in logging.getLogger("websockets.server").filters
               if isinstance(f, strih_tally.QuietStateReads)]
    assert len(filters) == 1


def test_main_installs_it_before_the_relay_runs():
    tree = ast.parse((REPO / "scripts" / "strih_tally.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    calls = [n for n in ast.walk(main) if isinstance(n, ast.Call)]

    def pos(name):
        hits = [c.lineno for c in calls if (isinstance(c.func, ast.Name) and c.func.id == name)
                or (isinstance(c.func, ast.Attribute) and c.func.attr == name)]
        assert hits, f"main() never calls {name}"
        return min(hits)

    assert pos("quiet_state_reads") < pos("run")

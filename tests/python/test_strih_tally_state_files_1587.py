"""issue 1587 (review 12.12.2026): strih-tally's two state files hold the owner's letter -> number
wishes (`wanted.json`) and each letter's last driver (`drivers.json`).

- A save must reach the disk before it replaces the old file: a rename of data still in the page
  cache can leave an empty file after a power cut, and the owner's wishes are gone at the next start.
- A broken file is kept aside as `<file>.bad`: the next save would otherwise overwrite the evidence.
- `SET-ID-OF` accepts the exact frame only: `$` also matched before a trailing newline."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "scripts"))
import strih_tally  # noqa: E402
import strih_tally_decision as d  # noqa: E402


def test_a_table_reaches_the_disk_before_it_replaces_the_old_one(tmp_path, monkeypatch):
    events = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        events.append("fsync")
        return real_fsync(fd)

    def replace(src, dst):
        events.append("replace")
        return real_replace(src, dst)

    monkeypatch.setattr(strih_tally.os, "fsync", fsync)
    monkeypatch.setattr(strih_tally.os, "replace", replace)
    path = tmp_path / "wanted.json"
    strih_tally.save_wanted(str(path), {"B": 3, "A": 7})
    assert json.loads(path.read_text()) == {"A": 7, "B": 3}
    assert events == ["fsync", "replace"]


@pytest.mark.parametrize("loader, name", [
    (strih_tally.load_wanted, "wanted.json"),
    (strih_tally.load_drivers, "drivers.json"),
])
@pytest.mark.parametrize("content", ["{not json", "[1, 2]"])
def test_a_broken_table_is_kept_aside_for_a_look(tmp_path, loader, name, content):
    path = tmp_path / name
    path.write_text(content)
    assert loader(str(path)) == {}
    assert (tmp_path / f"{name}.bad").read_text() == content
    assert not path.exists()


def test_a_kept_aside_table_survives_the_next_save(tmp_path):
    path = tmp_path / "drivers.json"
    path.write_text("{not json")
    assert strih_tally.load_drivers(str(path)) == {}
    strih_tally.save_json_table(str(path), {"A": "wifi"}, "tally drivers")
    assert json.loads(path.read_text()) == {"A": "wifi"}
    assert (tmp_path / "drivers.json.bad").read_text() == "{not json"


def test_a_missing_table_is_no_broken_one(tmp_path):
    assert strih_tally.load_wanted(str(tmp_path / "wanted.json")) == {}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("text", ["SET-ID-OF B 3\n", "SET-ID-OF B 3\r\n"])
def test_set_id_of_takes_the_exact_frame_only(text):
    assert d.parse_set_id_of(text) is None

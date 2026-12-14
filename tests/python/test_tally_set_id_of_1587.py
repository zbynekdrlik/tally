"""Issue 1587 (owner 11.12.2026): scripts/tally-set-id-of.py moves a light on WiFi by its letter."""
import importlib.util
import socket
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent.parent
spec = importlib.util.spec_from_file_location("tally_set_id_of", REPO / "scripts/tally-set-id-of.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def test_the_frame_is_the_firmware_command():
    assert mod.frame("A", "3") == "SET-ID-OF A 3"
    assert mod.frame(" b ", "07") == "SET-ID-OF B 7"
    assert mod.frame("Z", 99) == "SET-ID-OF Z 99"


@pytest.mark.parametrize("letter,camera", [("", "3"), ("AB", "3"), ("1", "3"), ("A", "0"), ("A", "100"),
                                           ("A", "-1"), ("A", "x"), ("Ä", "3")])
def test_a_bad_letter_or_camera_is_refused(letter, camera):
    with pytest.raises(ValueError):
        mod.frame(letter, camera)


def test_usage_errors_exit_2_and_send_nothing(capsys):
    assert mod.main(["AB", "3", "--host", "192.0.2.1"]) == 2
    assert "A-Z" in capsys.readouterr().err


def test_an_unreachable_strih_exits_1_naming_it(capsys):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port_free = s.getsockname()[1]
    s.close()
    mod.PORT = port_free
    assert mod.main(["A", "3", "--host", "127.0.0.1"]) == 1
    assert f"ws://127.0.0.1:{port_free}/" in capsys.readouterr().err


def test_no_host_is_a_usage_error_and_sends_nothing(capsys):
    # camera-box#1599: the strih address comes from the fleet table, never a default baked in here
    assert mod.main(["A", "3"]) == 2
    assert "--host" in capsys.readouterr().err

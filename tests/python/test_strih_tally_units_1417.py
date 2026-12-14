"""issue 1417: the strih-tally systemd units (moved from camera-box's test_strih_tally_install_1417.py,
camera-box#1599). The install + grade of these units (setup-strih step 16f, verify-strih item 42,
scripts/lib/strih-tally.sh) stays in camera-box, which installs a pinned tally release."""
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
UNIT_TPL = REPO / "systemd" / "strih-tally.service.in"
MDNS_UNIT = REPO / "systemd" / "strih-tally-mdns.service"

def test_the_tally_unit_template_runs_the_installed_service_as_the_operator():
    t = UNIT_TPL.read_text()
    assert t.count("User=@USER@") == 1
    assert "ExecStart=/usr/bin/python3 /usr/local/lib/camera-box/strih_tally.py --port 9240 --obs ws://127.0.0.1:4455" in t
    assert "Restart=always" in t and "WantedBy=multi-user.target" in t


def test_both_units_are_hardened():
    for unit in (UNIT_TPL, MDNS_UNIT):
        t = unit.read_text()
        for line in ("NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes"):
            assert line + "\n" in t, (unit.name, line)


def test_the_mdns_unit_announces_atemrpi_local_at_the_box_ip():
    t = MDNS_UNIT.read_text()
    assert "EnvironmentFile=/etc/default/strih-tally" in t
    assert "ExecStart=/usr/bin/avahi-publish -a -R atemrpi.local ${STRIH_TALLY_IP}" in t
    assert "Requires=avahi-daemon.service" in t and "Restart=always" in t

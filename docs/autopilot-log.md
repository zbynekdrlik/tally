# Autopilot log

- issue 9 (several stored WiFi networks, firmware v16): e700be0 (tally_nets.h + sketch), efbc0ee (docs), e009851 (pure tally_join_step), ef346cc (no roam scan while USB active, tally_join_cancel); tests test_tally_nets_9.py (C + C++ drivers); merged as 2ca09a2, release v0.1.5 (FW 16); SET-WIFI = put at front, dedupe SSID+password, wififp = front, cambox unchanged; live item open.
- 22.12.2026 #2 + #9 PR #12 -> v0.1.6 (ed48ffd): OTA `done` only on the light's JOIN; firmware v17 (join timer signed). Live: light C joined its second stored network when the first was refused.

# Autopilot log

- issue 9 (several stored WiFi networks, firmware v16): e700be0 (tally_nets.h + sketch), efbc0ee (docs), e009851 (pure tally_join_step), ef346cc (no roam scan while USB active, tally_join_cancel); tests test_tally_nets_9.py (C + C++ drivers); merged as 2ca09a2, release v0.1.5 (FW 16); SET-WIFI = put at front, dedupe SSID+password, wififp = front, cambox unchanged; live item open.
- 22.12.2026 #2 + #9 PR #12 -> v0.1.6 (ed48ffd): OTA `done` only on the light's JOIN; firmware v17 (join timer signed). Live: light C joined its second stored network when the first was refused.
- 22.12.2026 #1 PR #13 -> v0.1.7 (ae9ee72): firmware v18, the relay is given up only after 30 s of silence; the relay waits 40 s for a pong. #2 + #9 closed. Bench: 8 stalls of 11 s, 7 ridden, 1 cut by the old relay.
- 22.12.2026 #1 (WiFi drops): v0.1.7 proof run on SNV, 4 h on WiFi with no disconnect; parked ops-wait for the PP install (camera-box#1619)
- 23.12.2026 #15 PR #16 + #17 -> v0.1.9: a blank S3 light that does not read its USB gets its recovery flash. Lights E, F, G flashed by hand on cam2. v0.1.8 was never released (its main run failed on a racy test).
- 23.12.2026 #14 PR #18 -> v0.1.10: strih-tally follows vswitcher with --vswitcher (tried on its simulator).
- 23.12.2026 #15 PR #19 -> v0.1.11: strih-tally gives a new S3 light the first free letter; install camera-box#1654.
- 23.12.2026 #15 PR #20 -> v0.1.12: a blank light is flashed on air too (owner); light G wiped and back by itself in 32 s on cam2.
- 25.12.2026 #15 closed: v0.1.12 on cam2, cam3, cam5. #21: VERSION on dev is 1.0.0, out with the next ordinary release.
- 26.12.2026 #14 closed: vswitcher cuts on strih-snv, the lights follow cuts and fades. #21: the services report the release's number, v1.0.0.
- 26.12.2026 #21 closed: v1.0.0 read back on strih-snv, cam2, cam3 and cam5 (both services), installed by camera-box#1696.

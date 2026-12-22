/* tally#1 + tally#2 (firmware v12): the light's link decisions, pure C so pytest compiles them on the
 * host (as C and as C++, the way the Arduino build reads them): tests/python/test_tally_roam_heat_12.py.
 *
 * tally_roam_pick: Poprad 12.12.2026, lights on the mesh satellites held -75..-77 dBm and dropped every
 * 1-3 min while the main AP would have given them -65 dBm; the WiFi stack never leaves an AP it is
 * connected to. A light moves only when its link is weak (below TALLY_ROAM_WEAK_DBM) and another access
 * point of the SAME network is at least TALLY_ROAM_MARGIN_DB stronger: a small difference never makes
 * it hop back and forth.
 *
 * tally_heat_cap: the ESP32-S3 8x8 matrix runs hot (owner 11.12. + 12.12.2026: CPU and LEDs on the two
 * faces of one small board). Above 70 C the brightness cap halves, above 80 C it drops to a quarter, but
 * never below TALLY_HEAT_MIN: the tally must stay readable, never dark. A step goes back down only
 * TALLY_HEAT_HYST_C below its threshold (review 15.12.2026: a chip at 70 C must not pump the brightness
 * every 10 s); no reading (NAN, or the ESP8266's -273 sentinel) never moves the step.
 *
 * tally_relay_silent (tally#1, firmware v18): the rig's WiFi stalls for seconds with the station still linked.
 * The relay connection is given up only when NOTHING came from the relay for TALLY_RELAY_SILENT_MS, neither a
 * pong nor a tally frame (the relay resends the state every 10 s): while frames arrive the colour is right.
 */
#ifndef TALLY_ROAM_H
#define TALLY_ROAM_H

#include <stdint.h>
#include <string.h>

#define TALLY_ROAM_WEAK_DBM (-70)
#define TALLY_ROAM_MARGIN_DB 8
#define TALLY_HEAT_WARM_C 70
#define TALLY_HEAT_HOT_C 80
#define TALLY_HEAT_MIN 6
#define TALLY_HEAT_HYST_C 3
#define TALLY_RELAY_SILENT_MS 30000

#ifdef __cplusplus
extern "C" {
#endif

/* The scan entry to move to, or -1 to stay. cur_rssi / cur_bssid: the link now (cur_bssid 6 bytes).
 * n entries: rssi[i], bssid + 6 * i, same_ssid[i] = 1 when entry i is this light's network. */
static inline int tally_roam_pick(int cur_rssi, const uint8_t *cur_bssid, int n, const int *rssi,
                                  const uint8_t *bssid, const uint8_t *same_ssid) {
  if (cur_rssi >= TALLY_ROAM_WEAK_DBM || cur_rssi == 0) return -1; /* 0 = no reading */
  int best = -1;
  for (int i = 0; i < n; i++) {
    if (!same_ssid[i]) continue;
    if (memcmp(bssid + 6 * i, cur_bssid, 6) == 0) continue;
    if (rssi[i] < cur_rssi + TALLY_ROAM_MARGIN_DB) continue;
    if (best < 0 || rssi[i] > rssi[best]) best = i;
  }
  return best;
}

/* 1 = nothing heard from the relay for TALLY_RELAY_SILENT_MS. Signed: an event handled after the loop took
 * its now lies in the future and is no silence. */
static inline int tally_relay_silent(uint32_t now, uint32_t last_pong, uint32_t last_frame) {
  return (int32_t)(now - last_pong) >= TALLY_RELAY_SILENT_MS && (int32_t)(now - last_frame) >= TALLY_RELAY_SILENT_MS;
}

/* The step threshold: step 1 (warm) from TALLY_HEAT_WARM_C, step 2 (hot) from TALLY_HEAT_HOT_C. */
static inline float tally_heat_threshold(int step) {
  return step >= 2 ? (float)TALLY_HEAT_HOT_C : (float)TALLY_HEAT_WARM_C;
}

/* 0 = cool, 1 = warm (half), 2 = hot (quarter): the step after reading temp_c, from step prev. Up at
 * once; down one step at a time while temp_c is TALLY_HEAT_HYST_C below that step's threshold. */
static inline int tally_heat_step_next(int prev, float temp_c) {
  if (!(temp_c > -100.0f)) return prev; /* NAN compares false: no reading */
  int up = temp_c < (float)TALLY_HEAT_WARM_C ? 0 : temp_c < (float)TALLY_HEAT_HOT_C ? 1 : 2;
  if (up >= prev) return up;
  while (prev > 0 && temp_c < tally_heat_threshold(prev) - (float)TALLY_HEAT_HYST_C) prev--;
  return prev;
}

/* The brightness cap at this step: cap, cap / 2, cap / 4, never below TALLY_HEAT_MIN (or cap). */
static inline uint8_t tally_heat_cap_at(uint8_t cap, int step) {
  if (step <= 0) return cap;
  unsigned v = step == 1 ? cap / 2u : cap / 4u;
  if (v < TALLY_HEAT_MIN) v = cap < TALLY_HEAT_MIN ? cap : TALLY_HEAT_MIN;
  return (uint8_t)v;
}

#ifdef __cplusplus
}
#endif

#endif /* TALLY_ROAM_H */

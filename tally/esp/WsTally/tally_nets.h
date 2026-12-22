// tally#9 (v16): a light remembers several WiFi networks, most recent first, and joins the best known one.
// Pure C (no Arduino), so tests/python/test_tally_nets_9.py compiles it on the host as C and C++.
//
// Why: before v16 a light held ONE WiFi. When the rig password changed (camera-box#1595), every WiFi-only
// light kept the old password and went dark until a cambox sent the new one over USB. With the history of
// what its cambox(es) sent, the old/new switch costs nothing.
//
// SET-WIFI keeps its wire format; tally_nets_put() puts the network at the FRONT. The same SSID with
// another password is ANOTHER network (the real case: the rig keeps its SSID and changes the password).
#ifndef TALLY_NETS_H
#define TALLY_NETS_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define TALLY_NETS_MAX 3
#define TALLY_NET_SSID_MAX 32
#define TALLY_NET_PASS_MAX 64

typedef struct {
  char ssid[TALLY_NET_SSID_MAX + 1];
  char pass[TALLY_NET_PASS_MAX + 1];
} tally_net;

// EEPROM: slot 0 keeps the v2 offsets (magic [1], SSID [2..34], password [35..99]), so a light updated
// over the air keeps its WiFi; slots 1.. follow the v5 bytes (170..), each the same 99-byte shape.
#define TALLY_NET_EE_SIZE (1 + (TALLY_NET_SSID_MAX + 1) + (TALLY_NET_PASS_MAX + 1)) // 99
#define TALLY_NET_EE_SLOT0 1
#define TALLY_NET_EE_MORE 170
#define TALLY_NET_EE_END (TALLY_NET_EE_MORE + (TALLY_NETS_MAX - 1) * TALLY_NET_EE_SIZE)

// the slot's magic byte; its SSID starts at +1, its password at +1 + 33
static inline int tally_net_ee_base(int k) {
  return k == 0 ? TALLY_NET_EE_SLOT0 : TALLY_NET_EE_MORE + (k - 1) * TALLY_NET_EE_SIZE;
}
static inline int tally_net_ee_ssid(int k) { return tally_net_ee_base(k) + 1; }
static inline int tally_net_ee_pass(int k) { return tally_net_ee_base(k) + 1 + TALLY_NET_SSID_MAX + 1; }

static inline int tally_net_is(const tally_net *net, const char *ssid, size_t sl, const char *pass, size_t pl) {
  return strlen(net->ssid) == sl && memcmp(net->ssid, ssid, sl) == 0 && strlen(net->pass) == pl &&
         memcmp(net->pass, pass, pl) == 0;
}

// Put (ssid, pass) at the front: already the front = 0 (nothing to store); stored further back = moved to
// the front; new = inserted at the front, the oldest past `max` dropped. Returns 1 when the list changed,
// -1 when a length is out of range (ssid 1..32, password 0..64). ssid / pass need no NUL (lengths given).
static inline int tally_nets_put(tally_net *nets, int *n, int max, const char *ssid, size_t sl, const char *pass,
                                 size_t pl) {
  if (sl == 0 || sl > TALLY_NET_SSID_MAX || pl > TALLY_NET_PASS_MAX || max < 1 || max > TALLY_NETS_MAX) return -1;
  int count = *n < 0 ? 0 : (*n > max ? max : *n);
  int found = -1;
  for (int i = 0; i < count; i++) {
    if (tally_net_is(&nets[i], ssid, sl, pass, pl)) {
      found = i;
      break;
    }
  }
  if (found == 0) {
    *n = count;
    return 0;
  }
  // the entries before the old place (or all, the oldest falling off a full list) move one back
  int last = found > 0 ? found : (count < max ? count : max - 1);
  for (int i = last; i > 0; i--) nets[i] = nets[i - 1];
  memset(&nets[0], 0, sizeof nets[0]);
  memcpy(nets[0].ssid, ssid, sl);
  memcpy(nets[0].pass, pass, pl);
  if (found < 0 && count < max) count++;
  *n = count;
  return 1;
}

// One scanned SSID: mark every stored network with that SSID as seen.
static inline void tally_nets_mark_seen(const tally_net *nets, int n, const char *ssid, uint8_t *seen) {
  for (int i = 0; i < n; i++) {
    if (strcmp(nets[i].ssid, ssid) == 0) seen[i] = 1;
  }
}

// The network to join: among the seen ones (seen == NULL: all), the fewest failed tries, then the most
// recent (the lowest index = what a cambox sent last). -1 = none seen.
static inline int tally_nets_pick(int n, const uint8_t *fails, const uint8_t *seen) {
  int best = -1;
  for (int i = 0; i < n; i++) {
    if (seen && !seen[i]) continue;
    if (best < 0 || fails[i] < fails[best]) best = i;
  }
  return best;
}

// The join timer (joinCheck in the sketch carries out what it returns). A begin() with no link for
// TALLY_JOIN_TRY_MS = a failed try; with 2+ networks stored that starts an async scan, whose result (or
// TALLY_JOIN_SCAN_TIMEOUT_MS without one) is followed by a pick. One network = no fallback (the core's
// auto-reconnect retries it, as before v16).
#define TALLY_JOIN_TRY_MS 20000u
#define TALLY_JOIN_SCAN_TIMEOUT_MS 15000u

typedef struct {
  uint32_t join_at; // the last begin(), or the last moment the link was up
  uint32_t scan_at;
  uint8_t scanning; // a join scan is in flight
  uint8_t linked;   // the link was up at the last step
} tally_join;

// actions, a bit set, carried out in this order
#define TALLY_JOIN_CANCEL_SCAN 1u // WiFi.scanDelete(): the scan is no longer wanted
#define TALLY_JOIN_LINKED 2u      // the link came up: clear the network's failed tries, log which one
#define TALLY_JOIN_FAILED 4u      // the network in use failed its try: count it
#define TALLY_JOIN_START_SCAN 8u  // disconnect + async scan
#define TALLY_JOIN_PICK 16u       // read the scan (scan_n >= 0) or not, free it, pick, join

// a begin() just happened (setup, the radio back on, SET-WIFI, a roam unpin, a join): the network gets its
// own TALLY_JOIN_TRY_MS. `linked` is left to the steps: a begin() while linked drops the link (the step
// then clears it) and an ESP32 still reporting the old association for a moment logs no false link-up.
static inline void tally_join_begun(tally_join *j, uint32_t now) {
  j->join_at = now;
}

// the scan in flight is no longer wanted (SET-WIFI gave the light a network): TALLY_JOIN_CANCEL_SCAN
// when there was one, so its result cannot move the light off that network
static inline unsigned tally_join_cancel(tally_join *j) {
  unsigned act = j->scanning ? TALLY_JOIN_CANCEL_SCAN : 0u;
  j->scanning = 0;
  return act;
}

// idle = the radio is off (a cambox drives the light) or no network is stored; hold = do not start a
// scan now (USB is active, so the radio goes off soon; or a roam scan runs); scan_n = WiFi.scanComplete()
// while scanning (-1 = still running, < -1 = failed, >= 0 = the number of APs)
static inline unsigned tally_join_step(tally_join *j, uint32_t now, int idle, int connected, int hold, int nets_n,
                                       int scan_n) {
  unsigned act = 0;
  if (idle) {
    if (j->scanning) act |= TALLY_JOIN_CANCEL_SCAN;
    j->scanning = 0;
    j->linked = 0;
    j->join_at = now;
    return act;
  }
  if (connected) {
    if (j->scanning) act |= TALLY_JOIN_CANCEL_SCAN;
    if (!j->linked) act |= TALLY_JOIN_LINKED;
    j->scanning = 0;
    j->linked = 1;
    j->join_at = now;
    return act;
  }
  j->linked = 0; // the link fell: the try is counted from the last moment it was up
  if (j->scanning) {
    if (scan_n == -1 && (uint32_t)(now - j->scan_at) <= TALLY_JOIN_SCAN_TIMEOUT_MS) return 0;
    j->scanning = 0;
    return TALLY_JOIN_PICK;
  }
  // signed: loop() takes `now` at its start, a begin() later in that pass stores a slightly LATER millis()
  // (v16 read that as 2^32 ms without a link: a failed try the moment USB went silent)
  if ((int32_t)(now - j->join_at) < (int32_t)TALLY_JOIN_TRY_MS) return 0;
  if (nets_n < 2) {
    j->join_at = now;
    return 0;
  }
  if (hold) return 0;
  j->scanning = 1;
  j->scan_at = now;
  return TALLY_JOIN_FAILED | TALLY_JOIN_START_SCAN;
}

#endif

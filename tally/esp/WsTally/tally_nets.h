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

#endif

/*
 * tally_button.h -- the button of the ESP32-C3 ring light (tally#2, v14). Pure C, no Arduino:
 * WsTally.ino feeds it the pressed state every loop, tests/python/test_tally_button_2.py compiles it
 * on the host. The same handling the lights had with their first firmware:
 *   - hold 1 s: the light shows its number, and for TALLY_BTN_WINDOW_MS a short press = the next number;
 *   - a short press outside that window: the next brightness step.
 */
#ifndef TALLY_BUTTON_H
#define TALLY_BUTTON_H

#include <stdint.h>

#define TALLY_BTN_DEBOUNCE_MS 30
#define TALLY_BTN_HOLD_MS 1000
#define TALLY_BTN_WINDOW_MS 6000
#define TALLY_BTN_MAX_ID 8

enum tally_btn_event { TALLY_BTN_NONE = 0, TALLY_BTN_SHOW, TALLY_BTN_NEXT_ID, TALLY_BTN_BRIGHTNESS };

typedef struct {
  uint8_t raw, down, held, window;
  uint32_t raw_at, down_at, window_at;
} tally_button;

/* One sample at `now` (ms, wraps): what the user asked for, or TALLY_BTN_NONE. */
static inline enum tally_btn_event tally_button_step(tally_button *b, int pressed, uint32_t now) {
  uint8_t p = pressed ? 1 : 0;
  if (b->window && !b->down && !b->raw && (uint32_t)(now - b->window_at) >= TALLY_BTN_WINDOW_MS) b->window = 0;
  if (p != b->raw) {
    b->raw = p;
    b->raw_at = now;
  }
  if (b->raw != b->down && (uint32_t)(now - b->raw_at) >= TALLY_BTN_DEBOUNCE_MS) {
    b->down = b->raw;
    if (b->down) {
      b->down_at = now;
      b->held = 0;
    } else if (!b->held) {
      if (!b->window) return TALLY_BTN_BRIGHTNESS;
      b->window_at = now;
      return TALLY_BTN_NEXT_ID;
    } else {
      b->window_at = now; /* the window counts from the release of the hold */
    }
  }
  if (b->down && !b->held && (uint32_t)(now - b->down_at) >= TALLY_BTN_HOLD_MS) {
    b->held = 1;
    b->window = 1;
    b->window_at = now;
    return TALLY_BTN_SHOW;
  }
  return TALLY_BTN_NONE;
}

static inline int tally_button_next_id(int id) {
  return (id < 1 || id >= TALLY_BTN_MAX_ID) ? 1 : id + 1;
}

/* 255 -> 130 -> 50 -> 255 (the firmware's own floor is 50) */
static inline int tally_button_next_luminance(int lumi) {
  return lumi > 130 ? 130 : lumi > 50 ? 50 : 255;
}

#endif

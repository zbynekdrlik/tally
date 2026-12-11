/*
 * tally_matrix.h -- what the 8x8 LED matrix of the ESP32-S3 tally light draws (issue 1587).
 *
 * Pure C, no Arduino: WsTally.ino includes it, and tests/python/test_tally_matrix_1587.py compiles it
 * on the host with gcc and reads the drawn pictures back.
 *
 * Wiring (Waveshare ESP32-S3-Matrix, the board the owner ordered 10.12.2026): 64 WS2812B in 8
 * PROGRESSIVE runs of 8, pixel index = row * 8 + col. Source: the Color / Game / HTTP demos of the
 * official archive https://files.waveshare.com/wiki/ESP32-S3-Matrix/ESP32-S3-Matrix-Demo.zip (linked
 * from https://www.waveshare.com/wiki/ESP32-S3-Matrix) index `row*8+col`; HTTP declares
 * NEO_MATRIX_TOP + NEO_MATRIX_LEFT + NEO_MATRIX_ROWS + NEO_MATRIX_PROGRESSIVE. The Font demo declares
 * TOP + RIGHT + COLUMNS + PROGRESSIVE, the same wiring turned 90 degrees: which edge is "up" depends
 * on how the board is mounted, so the picture is turned by a rotation (0..3 quarter turns clockwise).
 */
#ifndef TALLY_MATRIX_H
#define TALLY_MATRIX_H

#include <stdint.h>

#define TALLY_MATRIX_N 8

/* Digits 0-9, 5 columns x 7 rows, bit 4 = the left column (the classic 5x7 LCD digits). */
static const uint8_t TALLY_FONT_5X7[10][7] = {
  {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E}, /* 0 */
  {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E}, /* 1 */
  {0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F}, /* 2 */
  {0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E}, /* 3 */
  {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02}, /* 4 */
  {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E}, /* 5 */
  {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E}, /* 6 */
  {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}, /* 7 */
  {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E}, /* 8 */
  {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C}, /* 9 */
};

/* Letters A-Z, 5 columns x 7 rows, bit 4 = the left column (the HD44780 A00 ROM shapes): the light's
 * own letter, blinked with its number while it runs on WiFi (issue 1587, owner 11.12.2026). */
static const uint8_t TALLY_FONT_5X7_ALPHA[26][7] = {
  {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}, /* A */
  {0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E}, /* B */
  {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E}, /* C */
  {0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C}, /* D */
  {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F}, /* E */
  {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10}, /* F */
  {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F}, /* G */
  {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}, /* H */
  {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E}, /* I */
  {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C}, /* J */
  {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}, /* K */
  {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F}, /* L */
  {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11}, /* M */
  {0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11}, /* N */
  {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}, /* O */
  {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10}, /* P */
  {0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D}, /* Q */
  {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11}, /* R */
  {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E}, /* S */
  {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}, /* T */
  {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}, /* U */
  {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04}, /* V */
  {0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0A}, /* W */
  {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11}, /* X */
  {0x11, 0x11, 0x11, 0x0A, 0x04, 0x04, 0x04}, /* Y */
  {0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F}, /* Z */
};

/* Digits 0-9, 3 columns x 5 rows, bit 2 = the left column (two of them fit side by side). */
static const uint8_t TALLY_FONT_3X5[10][5] = {
  {0x7, 0x5, 0x5, 0x5, 0x7}, /* 0 */
  {0x2, 0x6, 0x2, 0x2, 0x7}, /* 1 */
  {0x7, 0x1, 0x7, 0x4, 0x7}, /* 2 */
  {0x7, 0x1, 0x7, 0x1, 0x7}, /* 3 */
  {0x5, 0x5, 0x7, 0x1, 0x1}, /* 4 */
  {0x7, 0x4, 0x7, 0x1, 0x7}, /* 5 */
  {0x7, 0x4, 0x7, 0x5, 0x7}, /* 6 */
  {0x7, 0x1, 0x1, 0x1, 0x1}, /* 7 */
  {0x7, 0x5, 0x7, 0x5, 0x7}, /* 8 */
  {0x7, 0x5, 0x7, 0x1, 0x7}, /* 9 */
};

/* The wiring index of picture cell (x to the right, y down) with the picture turned `rotation`
 * quarter turns clockwise on the board. */
static inline int tally_matrix_index(int x, int y, int rotation) {
  int col, row;
  switch (rotation & 3) {
    case 1: col = TALLY_MATRIX_N - 1 - y; row = x; break;
    case 2: col = TALLY_MATRIX_N - 1 - x; row = TALLY_MATRIX_N - 1 - y; break;
    case 3: col = y; row = TALLY_MATRIX_N - 1 - x; break;
    default: col = x; row = y; break;
  }
  return row * TALLY_MATRIX_N + col;
}

/* The centre 2x2 (the ring light's centre LED): the same four pixels in every rotation. */
static inline int tally_matrix_is_centre(int index) {
  int row = index / TALLY_MATRIX_N, col = index % TALLY_MATRIX_N;
  return (row == 3 || row == 4) && (col == 3 || col == 4);
}

static inline void tally_matrix_glyph(uint8_t cells[TALLY_MATRIX_N], const uint8_t *rows, int nrows, int width,
                                      int x0, int y0) {
  for (int r = 0; r < nrows; r++)
    for (int c = 0; c < width; c++)
      if (rows[r] & (1u << (width - 1 - c))) cells[y0 + r] |= (uint8_t)(1u << (x0 + c));
}

/* The tally number as a picture: cells[y] bit x = lit. 1-9 = one 5x7 digit, 10-99 = two 3x5 digits,
 * anything else (0 = no number assigned yet) = a short dash. */
static inline void tally_matrix_number(int id, uint8_t cells[TALLY_MATRIX_N]) {
  for (int y = 0; y < TALLY_MATRIX_N; y++) cells[y] = 0;
  if (id >= 1 && id <= 9) {
    tally_matrix_glyph(cells, TALLY_FONT_5X7[id], 7, 5, 1, 0);
  } else if (id >= 10 && id <= 99) {
    tally_matrix_glyph(cells, TALLY_FONT_3X5[id / 10], 5, 3, 0, 1);
    tally_matrix_glyph(cells, TALLY_FONT_3X5[id % 10], 5, 3, 4, 1);
  } else {
    cells[3] = 0x3C; /* x 2..5 */
  }
}

/* The light's letter as a picture: A-Z = one 5x7 letter, anything else (no letter set) = the dash. */
static inline void tally_matrix_letter(char letter, uint8_t cells[TALLY_MATRIX_N]) {
  for (int y = 0; y < TALLY_MATRIX_N; y++) cells[y] = 0;
  if (letter >= 'A' && letter <= 'Z') {
    tally_matrix_glyph(cells, TALLY_FONT_5X7_ALPHA[letter - 'A'], 7, 5, 1, 0);
  } else {
    cells[3] = 0x3C; /* x 2..5 */
  }
}

#endif /* TALLY_MATRIX_H */

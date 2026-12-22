/*
 * WebSocketClient.ino
 *
 *  Created on: 24.05.2015
 *
 */

#include <Arduino.h>
#include <EEPROM.h>

// issue 1587 (owner 10.12.2026): ONE sketch for both tally boards, the old ESP8266 ring lights and the
// new ESP32-S3 8x8 matrix lights. The protocol code below is shared; the per-board block is the only
// place a board differs (WiFi header, LED pin / count / colour order, where the id comes from, the
// brightness cap). tally/esp/build-firmware.sh compiles it for both.
#if defined(ESP8266)
#include <ESP8266WiFi.h>
#include <Hash.h>
#elif defined(CONFIG_IDF_TARGET_ESP32S3) || defined(CONFIG_IDF_TARGET_ESP32C3)
#include <WiFi.h>
#else
#error "WsTally builds for the ESP8266 (Wemos D1 mini), the ESP32-S3 (8x8 matrix) or the ESP32-C3 (7-LED ring) only"
#endif
#include <ArduinoOTA.h>
//#include <ArduinoJson.h>

#include <WebSocketsClient.h>

#include <Adafruit_NeoPixel.h>

#include "tally_matrix.h"
// issue 1595: the fingerprint of the stored WiFi in VERSION (wififp=), so a cambox sees which WiFi it holds
#include "tally_wifi_fp.h"
// tally#1 + tally#2 (v12): roam to a stronger AP of the same WiFi; the S3's brightness steps down when hot
#include "tally_roam.h"
// tally#2 (v14): the button of the ESP32-C3 ring light (it has no DIP switches)
#include "tally_button.h"
// tally#9 (v16): several stored WiFi networks, most recent first; the light joins the best known one
#include "tally_nets.h"

#if defined(ESP8266)
// The old lights: Wemos D1 mini + CH340 USB serial (USB id 1a86), a 7-pixel NeoPixel ring on GPIO0
// (pixel 0 = the centre), the id from four DIP switches.
#define BOARD_NAME "esp8266"
#define LED_PIN 0 //14;
#define NUMPIXELS 7 // Popular NeoPixel ring size
#define LED_TYPE (NEO_GRB + NEO_KHZ800)
#define HAS_DIP 1
#define LED_MATRIX 0
#define BRIGHTNESS_CAP 255
#elif defined(CONFIG_IDF_TARGET_ESP32C3)
// tally#2 (v13, 16.12.2026): the ESP32-C3 ring lights at PP (native USB, id 303a like the S3). They came
// with a foreign firmware ("tally-c3") that speaks the relay's protocol on WiFi only and switches the USB
// pads off at boot, so a cambox could never drive them. The wiring is read from that firmware's led_init:
// 7 WS2812 (GRB, pixel 0 = the centre) on GPIO6, GPIO7 driven low, a button to ground on GPIO9 (BOOT).
#define BOARD_NAME "esp32c3"
#define LED_PIN 6
#define LED_LOW_PIN 7
#define BUTTON_PIN 9 // to ground; held at power-on it is the chip's own download mode
#define NUMPIXELS 7
#define LED_TYPE (NEO_GRB + NEO_KHZ800)
#define HAS_DIP 0
#define LED_MATRIX 0
#define BRIGHTNESS_CAP 255
#else
// issue 1587: the ESP32-S3 8x8 matrix light. The owner's board (AliExpress 1005007117950999, "ESP32-S3
// Matrix ... 8x8 RGB LED Matrix", Type-C) is the Waveshare ESP32-S3-Matrix design. Native USB
// (USB-Serial/JTAG, USB id 303a): `Serial` is that port, built with CDCOnBoot=cdc. From the official
// demo archive https://files.waveshare.com/wiki/ESP32-S3-Matrix/ESP32-S3-Matrix-Demo.zip (WS_Matrix.h:
// RGB_Control_PIN 14, RGB_COUNT 64; NEO_GRB in the NeoMatrix demos that draw pure red) and the wiki
// https://www.waveshare.com/wiki/ESP32-S3-Matrix ("the LED brightness should not be set too high, it
// will cause a rapid temperature increase ... damage to the board"; its demos use 40-60 of 255).
// Wiring + rotation: tally_matrix.h. A clone or another S3 matrix board = change these lines; the
// first delivered board is read back live (pin, colour order, which edge is up) before any rollout.
#define BOARD_NAME "esp32s3"
#define LED_PIN 14
#define NUMPIXELS 64
// issue 1587 (owner 11.12.2026, the first delivered board): with NEO_GRB the matrix showed red as green
// and green as red, so its WS2812 take the bytes in RGB order (the ESP8266 ring stays NEO_GRB).
#define LED_TYPE (NEO_RGB + NEO_KHZ800)
#define MATRIX_ROTATION 0 // quarter turns clockwise, so the number stands upright as mounted
#define HAS_DIP 0         // no DIP switches: the id is the cambox's SET-ID, stored (EE_ID)
#define LED_MATRIX 1
// issue 1587 v7 (owner 11.12.2026: "strasne je horuce"): 40 ran hot with the whole matrix red
#define BRIGHTNESS_CAP 24 // 64 LEDs on one USB port: full red ~ 64 x 20 mA x 24/255 = 120 mA
#endif

// issue 1578: the firmware version a cambox compares against the firmware it carries; bump it on
// every change to this file (tally/esp/FIRMWARE_VERSION holds the same number for the cambox side).
// v11 (issue 1595): VERSION carries wififp=, the fingerprint of the stored WiFi.
// v12 (tally#1, tally#2): LINK rssi= temp= to the relay every 10 s, roaming to a stronger AP, the heat guard.
// v13 (tally#2): the ESP32-C3 ring light, a third board. v14: its button (number, brightness).
// v15 (tally#2, owner 18.12.2026): the C3's onboard LED dark, the heartbeat, the button's dots + fill.
// v16 (tally#9): up to TALLY_NETS_MAX stored WiFi networks; a failed join falls back to another one.
// v17 (tally#9): the working network is no longer counted as failed the moment USB goes silent.
// v18 (tally#1): a WiFi stall of a few seconds no longer cuts the relay connection; a disconnect says why.
#define FW_VERSION 18

// EEPROM layout: [0] luminance, [1] WIFI_MAGIC when a WiFi is stored, [2..34] SSID, [35..99] password
// (v2), [100] OTA_MAGIC when an OTA password is stored, [101..165] the OTA password (v3, after v2's bytes,
// so a v2 light keeps its WiFi on the update), [166] ID_MAGIC when an id is stored, [167] the id (v4,
// ESP32-S3 only, issue 1587), [168] LETTER_MAGIC when a letter is stored, [169] the light's letter A-Z
// (v5, both boards, issue 1587). A firmware update over USB or OTA writes only the app region on the
// ESP8266, so all of it survives the update; on the ESP32-S3 (EEPROM = NVS) an OTA update keeps it and
// a USB flash of the merged image clears it (the cambox sends WiFi, OTA password and id again at once).
// v16 (tally#9): [170..268] and [269..367] = WiFi slots 1 and 2, each [base] WIFI_MAGIC, +1 SSID, +34
// password, the shape of slot 0 at [1] (tally_nets.h); slot 0 = the most recent, so v15's WiFi stays it.
#define EEPROM_SIZE TALLY_NET_EE_END
#define EE_LUMI 0
#define EE_WIFI_MAGIC 1
#define EE_SSID 2
#define EE_SSID_MAX 32
#define EE_PASS 35
#define EE_PASS_MAX 64
#define WIFI_MAGIC 0xA5
#define EE_OTA_MAGIC 100
#define EE_OTA 101
#define EE_OTA_MAX 64
#define OTA_MAGIC 0x5A
#define EE_ID_MAGIC 166
#define EE_ID 167
#define ID_MAGIC 0x1D
#define EE_LETTER_MAGIC 168
#define EE_LETTER 169
#define LETTER_MAGIC 0x4C
// tally#9: slot 0 of tally_nets.h IS the v2 WiFi bytes, and slots 1.. start right after the letter
static_assert(EE_WIFI_MAGIC == TALLY_NET_EE_SLOT0 && EE_SSID == EE_WIFI_MAGIC + 1 &&
                  EE_PASS == EE_SSID + EE_SSID_MAX + 1, "tally_nets.h slot 0 = the v2 WiFi bytes");
static_assert(EE_SSID_MAX == TALLY_NET_SSID_MAX && EE_PASS_MAX == TALLY_NET_PASS_MAX, "WiFi lengths");
static_assert(TALLY_NET_EE_MORE == EE_LETTER + 1, "tally_nets.h slots 1.. follow the v5 bytes");
// issue 1587 (owner 11.12.2026): the light's own letter (A, B, C, ... one per board, set once over USB
// with SET-LETTER), so the owner can name it ("A") when it should move to another camera; 0 = none.
char light_letter = 0;
// issue 1578 v3: ArduinoOTA for the WiFi-only lights (hand cameras behind a Teradek): the venue strih
// pushes the firmware it carries (espota). No password stored = no OTA listener at all.
char ota_pass[EE_OTA_MAX + 1] = "";
bool ota_started = false;
// set by the USB "UPDATING" line: the violet stays until the flash resets the chip
bool updating = false;
unsigned long updating_since = 0;
#define UPDATING_MAX_MS 120000 // a flash that never came: back to normal after 2 min

// issue 1578: no secret in the firmware. The WiFi comes from EEPROM (a "SET-WIFI" line on USB, sent
// by the cambox from its root-only config); a local dev build may still compile one in as the default.
#if __has_include("secrets.h")
#include "secrets.h"
#else
#define WIFI_SSID ""
#define WIFI_PASS ""
#endif
// the network in use (the one being joined): one of nets[], net_cur
char wifi_ssid[EE_SSID_MAX + 1] = "";
char wifi_pass[EE_PASS_MAX + 1] = "";
// tally#9 (v16): the stored networks, most recent first (nets[0] = what a cambox sent last)
tally_net nets[TALLY_NETS_MAX];
int nets_n = 0;
int net_cur = 0;
uint8_t net_fails[TALLY_NETS_MAX]; // failed tries since power-on or the last SET-WIFI; a link clears it
// a begin() with no link for TALLY_JOIN_TRY_MS = a failed try: with 2+ networks stored the light scans
// (async) and joins the best one (joinCheck, the timer in tally_join_step); one network stored =
// auto-reconnect retries it, as before v16
tally_join join = {};

// issue 1578: ONE firmware for both venues. tally.lan is the venue's strih on both routers
// (SNV -> strih-snv, PP -> strih-pp), unicast DNS, no mDNS needed.
#define HOST "tally.lan"
#define PORT 9240 // Enter server port

// issue 1578: the USB port (UART0 on the ESP8266, the USB-Serial/JTAG on the ESP32-S3), so a light on
// a USB port shows its own log
#define USE_SERIAL Serial

// issue 1578 (owner 8.12.2026): a light plugged into its cambox's USB is driven over USB; WiFi is the
// fallback. The cambox sends the same text frames as the WebSocket (TALLY-PVW n, TALLY-PGM n, ...),
// one per line, plus "PING" at least every 2 s. USB is the active source while a line arrived within
// USB_TIMEOUT_MS; then WebSocket frames are ignored. Silent USB = the light follows the WebSocket.
#define USB_TIMEOUT_MS 5000
#define USB_LINE_MAX 128 // a SET-WIFI line carries the SSID + password
char usb_line[USB_LINE_MAX + 1];
size_t usb_len = 0;
bool usb_seen = false;
unsigned long usb_last = 0;
bool usb_was_active = false;
// issue 1587 (owner 11.12.2026: "ked je pripojene do camboxu ... vtedy ma vypnute wifi lebo wifi je
// nestabilne a nech ho nezatazuje"): USB active this long = the cambox drives the light, the WiFi radio
// goes off; it comes back on the moment USB goes silent (USB_TIMEOUT_MS), so the light never goes dark.
#define WIFI_OFF_AFTER_USB_MS 10000
unsigned long usb_active_since = 0;
bool wifi_off = false;
// issue 1587: the WiFi-mode picture of a matrix light: its letter, then its number, IDENT_PHASE_MS each,
// in the tally colour
#define IDENT_PHASE_MS 700
int ident_phase = -1;
uint32_t ident_color = 0;

#if HAS_DIP
#define SW_1 16
#define SW_2 14
#define SW_3 12
#define SW_4 13
#endif

//ESP8266WiFiMulti WiFiMulti;
WebSocketsClient webSocket;

Adafruit_NeoPixel pixels(NUMPIXELS, LED_PIN, LED_TYPE);

bool tally_locked = false;

int luminance = 255; //at full

uint32_t black = pixels.Color(0, 0, 0);
#if LED_MATRIX
// issue 1587 v10: the matrix's idle dot under its 24/255 cap -- the ring's (100, 80, 60) came out at ~4 %
// and the owner read a running light as one that had not started
uint32_t gray = pixels.Color(255, 200, 150);
#else
uint32_t gray = pixels.Color(100, 80, 60);
#endif
uint32_t red = pixels.Color(255, 0, 0);
uint32_t green = pixels.Color(0, 255, 0);
uint32_t blue = pixels.Color(0, 0, 255);
uint32_t orange = pixels.Color(255, 100, 0);
uint32_t white = pixels.Color(255, 255, 255);
uint32_t violet = pixels.Color(255, 0, 250);
uint32_t pink = pixels.Color(255,190,200);
uint32_t yellow = pixels.Color(255, 200, 0);
// v15 (tally#2, from the friend's firmware): the idle dot flashes this for HB_MS on every TALLY-PGM/PVW
// (the relay resends both every 10 s), so a running light shows it is alive; dimmer than the gray
uint32_t heartbeat = pixels.Color(138, 54, 0);
#define HB_MS 40
unsigned long hb_until = 0;

// SET-LUMINANCE floor: 16 on the rings (v15 button step), 50 on the capped matrix (16 x 24/255 = dark)
#if LED_MATRIX
#define LUMI_MIN 50
#else
#define LUMI_MIN TALLY_LUMI_MIN
#endif
// v15: a brightness change is stored 3 s after the last one (a row of button presses = one flash write)
#define LUMI_SAVE_MS 3000
bool lumi_dirty = false;
unsigned long lumi_changed = 0;

int tally_id = 0;
// issue 1578 v3: the ESP8266's DIP switches give the id at power-on; a cambox overrides it with
// "SET-ID <n>" over USB (its camera number). There the override lives in RAM only: the next power-on
// counts the DIP switches again until a cambox assigns, so a hand light moved off a cambox never keeps
// a stale number. issue 1587: the ESP32-S3 has no DIP switches, so its SET-ID is stored (EE_ID) and is
// its id at the next power-on; id 0 = never assigned.
int boot_id = 0;
bool id_from_usb = false;
bool id_from_store = false;
// the id shown non-blocking at power-on and whenever SET-ID changes it: the ring blinks it in red,
// the matrix alternates the light's letter and its number for IDENT_SHOW_MS (loop() runs both; owner
// 11.12.2026: "ma blikat iba prvych 10sekund po pripojeni do elektriky")
int blink_steps = 0;
unsigned long blink_next = 0;
#define IDENT_SHOW_MS 10000
#define IDENT_DOTS_MS 3000 // v15: the C3's white dots, after power-on, a new number or a button hold

bool io_status = false;
bool wifi_status = false;
bool atem_status = true; //not handled for now

int pgm = 0;
int pvw = 0;
int trs = 0;

uint32_t signal_color = black;
int signal_region = -1;
int signal_lumi = -1;
uint32_t tally_color = gray;

//
unsigned long interval=100;
// Tracks the time since last event fired
unsigned long previousMillis=0;
//
bool signal_state = false;
//

String hostname = "ESP Tally";
String base_hostname = "ESP";

// What a colour lights (issue 1587, the ring's shapes on both boards): R_DOT = the ring's centre LED /
// the matrix's centre 2x2 (gray, the status blinks), R_RING = the six outer LEDs / everything but the
// matrix centre (green), R_ALL = everything (red, yellow, violet, black).
#define R_ALL 0
#define R_RING 1
#define R_DOT 2

bool inRegion(int i, int region) {
  if (region == R_ALL) return true;
#if LED_MATRIX
  bool centre = tally_matrix_is_centre(i);
#else
  bool centre = (i == 0);
#endif
  return region == R_DOT ? centre : !centre;
}

// tally#2 (v12): the cap the heat guard allows now (tally_heat_cap); the board's own cap while cool
uint8_t heat_cap = BRIGHTNESS_CAP;
int heat_step = 0;

// SET-LUMINANCE LUMI_MIN..255, scaled to the board's cap (issue 1587: the matrix never runs at 255) and,
// on the S3, to the heat guard's (tally#2).
uint8_t cappedBrightness(int lumi) {
  if (lumi < LUMI_MIN) {
    lumi = LUMI_MIN;
  } else if (lumi > 255) {
    lumi = 255;
  }
  return (uint8_t)((lumi * heat_cap) / 255);
}

// lumi < 0 = the light's own luminance; the idle gray passes its floor (tally_gray_luminance)
void doSignal(uint32_t color, int region = R_ALL, int lumi = -1){
  if (lumi < 0) lumi = luminance;
  if( color == signal_color && region == signal_region && lumi == signal_lumi ){
    return;
  }
  // the brightness first: setPixelColor scales by it once (setBrightness on drawn pixels is lossy)
  pixels.setBrightness(cappedBrightness(lumi));
  pixels.clear();
  for (int i = 0; i < NUMPIXELS; i++) {
    if (inRegion(i, region)) pixels.setPixelColor(i, color);
  }
  //send defined pattern to the led strip
  pixels.show();
  signal_color = color; //set last
  signal_region = region;
  signal_lumi = lumi;
}

#if defined(BUTTON_PIN)
// v15 (tally#2): the ring's LEDs by bit (tally_id_dots, the fill), redrawn only on a change; the next
// doSignal draws again (signal_color = 1, not a real colour)
uint32_t dots_mask = 0xFFFFFFFFu;
uint32_t dots_color = 0;
void drawDots(uint32_t color, uint32_t mask) {
  if (signal_color == 1 && mask == dots_mask && color == dots_color) return;
  pixels.setBrightness(cappedBrightness(luminance));
  pixels.clear();
  for (int i = 0; i < NUMPIXELS; i++) {
    if (mask & (1u << i)) pixels.setPixelColor(i, color);
  }
  pixels.show();
  signal_color = 1;
  dots_mask = mask;
  dots_color = color;
}
#endif

#if LED_MATRIX
// issue 1587: the tally number on the matrix (tally_matrix.h: one 5x7 digit, two 3x5 digits, a dash
// for none), white at the capped brightness.
void drawCells(const uint8_t cells[TALLY_MATRIX_N], uint32_t color) {
  pixels.setBrightness(cappedBrightness(luminance));
  pixels.clear();
  for (int y = 0; y < TALLY_MATRIX_N; y++) {
    for (int x = 0; x < TALLY_MATRIX_N; x++) {
      if (cells[y] & (1u << x)) pixels.setPixelColor(tally_matrix_index(x, y, MATRIX_ROTATION), color);
    }
  }
  pixels.show();
  signal_color = 1; // not a real colour: the next state is drawn again
}

// issue 1587 (owner 11.12.2026: "blikalo pismeno a na ake cislo je nastavene ... A1A1A1", then "iba prvych
// 10sekund po pripojeni do elektriky"): for IDENT_SHOW_MS after power-on or a new number the matrix
// alternates the light's letter and its camera number, white, or red / green when the camera is on air;
// redrawn only on a change.
void drawIdentity(unsigned long now, uint32_t color) {
  int phase = (int)((now / IDENT_PHASE_MS) % 2);
  if (phase == ident_phase && color == ident_color && signal_color == 1) return;
  uint8_t cells[TALLY_MATRIX_N];
  if (phase == 0) tally_matrix_letter(light_letter, cells); else tally_matrix_number(tally_id, cells);
  drawCells(cells, color);
  ident_phase = phase;
  ident_color = color;
}
#endif

#if !defined(ESP8266)
// "ESP-XXXXXX" from the MAC, the name an ESP8266 gives itself, so the JOIN names look alike
String espHostBase() {
  uint64_t mac = ESP.getEfuseMac(); // byte 0 = the first MAC octet
  char b[16];
  snprintf(b, sizeof b, "ESP-%02X%02X%02X", (unsigned)((mac >> 24) & 0xFF), (unsigned)((mac >> 32) & 0xFF),
           (unsigned)((mac >> 40) & 0xFF));
  return String(b);
}
#endif

bool usbActive(unsigned long now) {
  return usb_seen && (unsigned long)(now - usb_last) < USB_TIMEOUT_MS;
}

void parseMessage( uint8_t * payload );

// tally#9 (v16): the network in use = nets[k] (none stored: empty, USB only until SET-WIFI)
void useNet(int k) {
  net_cur = (k >= 0 && k < nets_n) ? k : 0;
  memset(wifi_ssid, 0, sizeof wifi_ssid);
  memset(wifi_pass, 0, sizeof wifi_pass);
  if (nets_n > 0) {
    strncpy(wifi_ssid, nets[net_cur].ssid, EE_SSID_MAX);
    strncpy(wifi_pass, nets[net_cur].pass, EE_PASS_MAX);
  }
}

// issue 1578: the WiFi from EEPROM, else the compiled-in default (dev builds). tally#9 (v16): every stored
// slot, most recent first (a slot without its magic or with an empty SSID is skipped); the front is used.
void loadWifi() {
  nets_n = 0;
  memset(nets, 0, sizeof nets);
  memset(net_fails, 0, sizeof net_fails);
  for (int k = 0; k < TALLY_NETS_MAX; k++) {
    if (EEPROM.read(tally_net_ee_base(k)) != WIFI_MAGIC) continue;
    tally_net *net = &nets[nets_n];
    for (int i = 0; i < EE_SSID_MAX; i++) net->ssid[i] = (char)EEPROM.read(tally_net_ee_ssid(k) + i);
    for (int i = 0; i < EE_PASS_MAX; i++) net->pass[i] = (char)EEPROM.read(tally_net_ee_pass(k) + i);
    net->ssid[EE_SSID_MAX] = 0;
    net->pass[EE_PASS_MAX] = 0;
    if (net->ssid[0]) nets_n++;
    else memset(net, 0, sizeof *net);
  }
  if (nets_n == 0 && WIFI_SSID[0]) {
    strncpy(nets[0].ssid, WIFI_SSID, EE_SSID_MAX);
    strncpy(nets[0].pass, WIFI_PASS, EE_PASS_MAX);
    nets_n = 1;
  }
  useNet(0);
}

// tally#9 (v16): every slot written (an unused one loses its magic), one commit
void saveWifi() {
  for (int k = 0; k < TALLY_NETS_MAX; k++) {
    bool used = k < nets_n;
    for (int i = 0; i < EE_SSID_MAX; i++) EEPROM.write(tally_net_ee_ssid(k) + i, used ? (uint8_t)nets[k].ssid[i] : 0);
    for (int i = 0; i < EE_PASS_MAX; i++) EEPROM.write(tally_net_ee_pass(k) + i, used ? (uint8_t)nets[k].pass[i] : 0);
    EEPROM.write(tally_net_ee_base(k), used ? WIFI_MAGIC : 0);
  }
  EEPROM.commit();
}

// where the id came from: usb = a cambox's SET-ID this power-on, dip = the ESP8266's switches,
// nvs = the ESP32-S3's stored SET-ID, none = an ESP32-S3 never assigned (id 0)
const char *idSource() {
  if (id_from_usb) return "usb";
#if HAS_DIP
  return "dip";
#else
  return id_from_store ? "nvs" : "none";
#endif
}

void reportVersion() {
  // issue 1595: the first 8 hex of SHA-256(ssid TAB password) ('-' = none), never the password: its
  // cambox sends SET-WIFI when it is not the one of the cambox's own credential. tally#9 (v16): of the
  // FRONT network (what a cambox sent last), whichever one the light is joined to; nets= how many it holds
  char fp[9] = "-";
  if (nets_n > 0) tally_wifi_fp(nets[0].ssid, nets[0].pass, fp);
  USE_SERIAL.printf("VERSION %d wifi=%s wififp=%s nets=%d id=%d src=%s ota=%s board=%s letter=%c\n", FW_VERSION,
                    nets_n > 0 ? "set" : "none", fp, nets_n, tally_id, idSource(),
                    ota_pass[0] ? "set" : "none", BOARD_NAME, light_letter ? light_letter : '-');
}

void loadLetter() {
  char c = (char)EEPROM.read(EE_LETTER);
  light_letter = (EEPROM.read(EE_LETTER_MAGIC) == LETTER_MAGIC && c >= 'A' && c <= 'Z') ? c : 0;
}

// The JOIN the strih relay logs and lists: the hostname, then id / source / firmware version / board as
// key=value fields (strih_tally.py splits them; an older relay keeps the whole text as the name).
String joinText() {
  String text = "JOIN " + hostname + " id=" + String(tally_id) + " src=" + idSource() + " fw=" + String(FW_VERSION) +
               " board=" + BOARD_NAME;
  if (light_letter) text += String(" letter=") + light_letter;
  return text;
}

void startBlink() {
#if LED_MATRIX
  blink_steps = 1; // the letter + number until blink_next
  blink_next = millis() + IDENT_SHOW_MS;
  ident_phase = -1;
#elif defined(BUTTON_PIN)
  blink_steps = 1; // v15: the number as white dots until blink_next
  blink_next = millis() + IDENT_DOTS_MS;
#else
  blink_steps = tally_id * 2;
  blink_next = millis();
#endif
}

// issue 1587: the ESP32-S3 keeps its SET-ID over a power-on (it has no DIP switches); written only
// when it changes. The ESP8266 keeps SET-ID in RAM: its DIP switches are the id at the next power-on.
void saveId(int n) {
#if HAS_DIP
  (void)n;
#else
  if (EEPROM.read(EE_ID_MAGIC) == ID_MAGIC && EEPROM.read(EE_ID) == n) return;
  EEPROM.write(EE_ID, (uint8_t)n);
  EEPROM.write(EE_ID_MAGIC, ID_MAGIC);
  EEPROM.commit();
#endif
}

// "SET-ID <n>" (USB only): the cambox's camera number. A change shows the new id, renames the WiFi
// hostname and re-JOINs the relay, so strih-tally lists the new number at once.
void applyId(int n, bool from_usb) {
  bool changed = (n != tally_id) || (from_usb && !id_from_usb);
  if (from_usb) {
    id_from_usb = true;
  } else {
    // issue 1587: SET-ID-OF over WiFi: the S3 stores it (src=nvs); the ESP8266 keeps it until power-on
    id_from_usb = false;
    id_from_store = true;
  }
  if (!changed) return; // the cambox re-sends it every ~10 s: quiet unless it changes
  USE_SERIAL.printf("ID-SET %d (was %d, power-on %d, %s)\n", n, tally_id, boot_id, from_usb ? "usb" : "wifi");
  tally_id = n;
  saveId(n);
  hostname = base_hostname + "-" + tally_id;
  WiFi.hostname(hostname);
  startBlink();
  if (io_status) {
    String message = joinText();
    webSocket.sendTXT(message);
  }
  reportVersion();
}

void setId(const char *arg) {
  int n = atoi(arg);
  if (n < 1 || n > 99) {
    USE_SERIAL.printf("ID-SET refused (want SET-ID <1..99>)\n");
    return;
  }
  applyId(n, true);
}

// "SET-ID-OF <letter> <n>" (issue 1587, owner 11.12.2026): re-assign a light by its letter while it runs
// on WiFi; every other light ignores it. A light its cambox drives keeps that cambox's number.
void setIdOf(const char *arg, unsigned long now) {
  char c = arg[0];
  if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
  if (!light_letter || c != light_letter || arg[1] != ' ') return;
  int n = atoi(arg + 2);
  if (n < 1 || n > 99) {
    USE_SERIAL.printf("ID-SET refused (want SET-ID-OF <letter> <1..99>)\n");
    return;
  }
  if (usbActive(now)) {
    USE_SERIAL.printf("ID-SET %d by letter refused: a cambox drives this light over USB\n", n);
    return;
  }
  applyId(n, false);
}

// "SET-LETTER <A-Z>" (USB only): the light's own letter, stored on both boards.
void setLetter(const char *arg) {
  char c = arg[0];
  if (c >= 'a' && c <= 'z') c = (char)(c - 'a' + 'A');
  if (c < 'A' || c > 'Z' || arg[1] != 0) {
    USE_SERIAL.printf("LETTER-SET refused (want SET-LETTER <A-Z>)\n");
    return;
  }
  if (c != light_letter) {
    EEPROM.write(EE_LETTER, (uint8_t)c);
    EEPROM.write(EE_LETTER_MAGIC, LETTER_MAGIC);
    EEPROM.commit();
    light_letter = c;
    ident_phase = -1;
    if (io_status) {
      String message = joinText();
      webSocket.sendTXT(message);
    }
  }
  USE_SERIAL.printf("LETTER-SET %c\n", light_letter);
  reportVersion();
}

// the WiFi station with this board's settings (setup, and back on after a cambox let go of the light)
void wifiStation() {
#if defined(ESP8266)
  WiFi.mode(WIFI_STA);
  WiFi.setSleepMode(WIFI_NONE_SLEEP); // issue 1578: modem sleep drops frames + pongs on a busy AP
  WiFi.hostname(hostname);
#else
  WiFi.hostname(hostname); // the ESP32 takes the hostname only before the station starts
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false); // issue 1578: modem sleep drops frames + pongs on a busy AP
  // tally#1 (v12): join the strongest AP of the WiFi, not the first one the scan finds
  WiFi.setScanMethod(WIFI_ALL_CHANNEL_SCAN);
  WiFi.setSortMethod(WIFI_CONNECT_AP_BY_SIGNAL);
#endif
  WiFi.setAutoReconnect(true);
  if (wifi_ssid[0]) WiFi.begin(wifi_ssid, wifi_pass); // none stored: USB only until SET-WIFI
  tally_join_begun(&join, millis()); // tally#9: its TALLY_JOIN_TRY_MS before another network is tried
}

// issue 1587: the radio off while a cambox drives the light, back on when USB goes silent.
void radioFollowUsb(bool usb_active, unsigned long now) {
  if (usb_active && !wifi_off && (unsigned long)(now - usb_active_since) >= WIFI_OFF_AFTER_USB_MS) {
    webSocket.disconnect();
    io_status = false;
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
    wifi_off = true;
    USE_SERIAL.printf("[wifi] off t=%lus: the cambox drives this light over USB\n", now / 1000);
  } else if (!usb_active && wifi_off) {
    wifiStation();
    wifi_off = false;
    USE_SERIAL.printf("[wifi] on t=%lus: USB went silent\n", now / 1000);
  }
}

void loadOta() {
  if (EEPROM.read(EE_OTA_MAGIC) == OTA_MAGIC) {
    for (int i = 0; i < EE_OTA_MAX; i++) ota_pass[i] = (char)EEPROM.read(EE_OTA + i);
    ota_pass[EE_OTA_MAX] = 0;
  } else {
    ota_pass[0] = 0;
  }
}

// "SET-OTA <password>" (USB only, never from the WebSocket): store the OTA password. The listener
// starts once WiFi is up; a CHANGED password takes effect at the next power-on (ArduinoOTA fixes it
// when it starts).
void setOta(const char *arg) {
  size_t pl = strlen(arg);
  if (pl == 0 || pl > EE_OTA_MAX) {
    USE_SERIAL.printf("OTA-SET refused (want SET-OTA <password 1-%d>)\n", EE_OTA_MAX);
    return;
  }
  // the cambox sends it once per session: an unchanged password costs no EEPROM write
  if (strcmp(arg, ota_pass) == 0) {
    USE_SERIAL.printf("OTA-SET ok (unchanged)\n");
    return;
  }
  for (int i = 0; i < EE_OTA_MAX; i++) EEPROM.write(EE_OTA + i, i < (int)pl ? arg[i] : 0);
  EEPROM.write(EE_OTA_MAGIC, OTA_MAGIC);
  EEPROM.commit();
  bool was = ota_pass[0] != 0;
  loadOta();
  USE_SERIAL.printf("OTA-SET ok%s\n", (ota_started && was) ? " (the running listener keeps the old password until power-on)" : "");
}

void startOta() {
  if (ota_started || !ota_pass[0]) return;
  ArduinoOTA.setHostname(hostname.c_str());
  ArduinoOTA.setPassword(ota_pass);
  // the "updating, do not unplug" signal: violet, blinking with the progress (loop() does not run
  // during the transfer). Safe against a power cut: the image goes to free flash and is MD5-checked
  // before it is marked to boot, so a cut during the download keeps the old firmware.
  ArduinoOTA.onStart([]() { USE_SERIAL.printf("[ota] start\n"); doSignal(violet); });
  ArduinoOTA.onProgress([](unsigned int done, unsigned int total) {
    unsigned int step = total ? (done * 20u) / total : 0;
    doSignal((step % 2) ? black : violet);
  });
  ArduinoOTA.onEnd([]() { USE_SERIAL.printf("[ota] end, rebooting\n"); });
  ArduinoOTA.onError([](ota_error_t e) { USE_SERIAL.printf("[ota] error %u\n", (unsigned)e); });
#if defined(ESP8266)
  ArduinoOTA.begin(false); // no mDNS: strih-tally pushes to the IP its JOIN came from
#else
  // issue 1587: the ESP32 listens on 3232 by default; 8266 keeps ONE port for every light. Its
  // ArduinoOTA authenticates with SHA-256, so the strih pushes with the esp32 core's espota.py.
  ArduinoOTA.setPort(8266);
  ArduinoOTA.setMdnsEnabled(false); // no mDNS: strih-tally pushes to the IP its JOIN came from
  ArduinoOTA.begin();
#endif
  ota_started = true;
  USE_SERIAL.printf("[ota] listening on %s:8266\n", WiFi.localIP().toString().c_str());
}

// "SET-WIFI <ssid>\t<password>" (USB only, never from the WebSocket): store it and join it now.
void setWifi(const char *arg) {
  const char *tab = strchr(arg, '\t');
  size_t sl = tab ? (size_t)(tab - arg) : 0;
  size_t pl = tab ? strlen(tab + 1) : 0;
  if (!tab || sl == 0 || sl > EE_SSID_MAX || pl > EE_PASS_MAX) {
    USE_SERIAL.printf("WIFI-SET refused (want SET-WIFI <ssid>TAB<password>, ssid 1-%d, password 0-%d)\n", EE_SSID_MAX, EE_PASS_MAX);
    return;
  }
  // tally#9 (v16): the network goes to the FRONT; an older one stays stored (the same SSID with the old
  // password included), the oldest past TALLY_NETS_MAX is dropped. Already the stored front = unchanged:
  // no EEPROM write and no reconnect (a sender may repeat it).
  int put = tally_nets_put(nets, &nets_n, TALLY_NETS_MAX, arg, sl, tab + 1, pl);
  if (put == 0 && EEPROM.read(EE_WIFI_MAGIC) == WIFI_MAGIC) {
    USE_SERIAL.printf("WIFI-SET ok (unchanged)\n");
    reportVersion();
    return;
  }
  saveWifi();
  memset(net_fails, 0, sizeof net_fails);
  useNet(0);
  USE_SERIAL.printf("WIFI-SET ok ssid=%s (the most recent of %d stored)\n", wifi_ssid, nets_n);
  reportVersion();
  // issue 1595: a radio its cambox switched off (issue 1587) stays off: only stored here, wifiStation()
  // joins it when USB goes silent. A begin() would turn the radio on for the rest of the USB session.
  if (!wifi_off) {
    // tally#9: a join scan in flight would move the light off the network it was just given
    if (tally_join_cancel(&join) & TALLY_JOIN_CANCEL_SCAN) WiFi.scanDelete();
    WiFi.disconnect();
    WiFi.begin(wifi_ssid, wifi_pass);
    tally_join_begun(&join, millis());
  }
}

// issue 1578: read the USB serial lines; a complete line is a frame (or PING)
void readUsb(unsigned long now) {
  while (USE_SERIAL.available() > 0) {
    int c = USE_SERIAL.read();
    if (c < 0) break;
    if (c == '\r') continue;
    if (c == '\n') {
      usb_line[usb_len] = 0;
      if (usb_len > 0) {
        usb_seen = true;
        usb_last = now;
        if (strcmp(usb_line, "VERSION?") == 0) {
          reportVersion();
        } else if (strncmp(usb_line, "SET-WIFI ", 9) == 0) {
          USE_SERIAL.printf("[usb] SET-WIFI (password not logged)\n");
          setWifi(usb_line + 9);
        } else if (strncmp(usb_line, "SET-OTA ", 8) == 0) {
          USE_SERIAL.printf("[usb] SET-OTA (password not logged)\n");
          setOta(usb_line + 8);
        } else if (strcmp(usb_line, "UPDATING") == 0) {
          // issue 1578 v3: the cambox's last line before an esptool flash: violet = "updating, do
          // not unplug". esptool resets the chip into its ROM loader next, so the ring stays as is.
          USE_SERIAL.printf("[usb] UPDATING: a flash follows\n");
          updating = true;
          updating_since = now;
          doSignal(violet);
        } else if (strncmp(usb_line, "SET-ID ", 7) == 0) {
          setId(usb_line + 7);
        } else if (strncmp(usb_line, "SET-LETTER ", 11) == 0) {
          setLetter(usb_line + 11);
        } else if (strcmp(usb_line, "PING") != 0) {
          USE_SERIAL.printf("[usb] %s\n", usb_line);
          parseMessage((uint8_t *)usb_line);
        }
      }
      usb_len = 0;
    } else if (usb_len < USB_LINE_MAX) {
      usb_line[usb_len++] = (char)c;
    } else {
      usb_len = 0; // an overlong line is garbage: drop it
      USE_SERIAL.printf("[usb] dropped an overlong line\n");
    }
  }
}

// tally#1 (v18): when the relay was last heard; tally_relay_silent() decides on them, the disconnect line
// shows them (both ages 30 s = the light gave up; a small one = the relay or the WiFi ended the connection)
unsigned long last_pong_ms = 0;
unsigned long last_frame_ms = 0;

void webSocketEvent(WStype_t type, uint8_t * payload, size_t length) {

	switch(type) {
    case WStype_ERROR:
      USE_SERIAL.printf("[WSc] Error!!!\n");
      break;
		case WStype_DISCONNECTED:
      if (io_status) {
        USE_SERIAL.printf("[WSc] Disconnected! t=%lus rssi=%d pong_age=%lums frame_age=%lums\n", millis() / 1000,
                          (int)WiFi.RSSI(), millis() - last_pong_ms, millis() - last_frame_ms);
      } else { // the library's event for a try that never became a connection
        USE_SERIAL.printf("[WSc] connection try failed t=%lus rssi=%d\n", millis() / 1000, (int)WiFi.RSSI());
      }
      io_status = false;
			break;
		case WStype_CONNECTED: {
			USE_SERIAL.printf("[WSc] Connected to url: %s t=%lus rssi=%d\n", payload, millis() / 1000, (int)WiFi.RSSI());
      io_status = true;
      last_pong_ms = last_frame_ms = millis();
      doSignal(white, R_DOT);
			// send message to server when Connected
      String message = joinText();
			webSocket.sendTXT(message);
		}
			break;
		case WStype_TEXT:
      last_frame_ms = millis();
			USE_SERIAL.printf("[WSc] get text: %s\n", payload);
      //String message = (char*)payload;
      if (usbActive(millis())) {
        USE_SERIAL.printf("[WSc] ignored (USB is the active source)\n");
      } else {
        parseMessage(payload);
      }
			break;
		case WStype_BIN:
			USE_SERIAL.printf("[WSc] get binary length: %u\n", (unsigned)length);
			//hexdump(payload, length);
			break;
    case WStype_PING:
      // pong will be send automatically
      //USE_SERIAL.printf("[WSc] get ping\n");
      break;
    case WStype_PONG:
      // answer to a ping we send
      last_pong_ms = millis();
      USE_SERIAL.printf("[WSc] get pong t=%lus\n", millis() / 1000);
      break;
    default:
      USE_SERIAL.printf("[WSc] Default event\n");
      break;
    }

}

String converter(uint8_t *str){
    String message = String((char *)str);
    message.trim();
    return message;
}

void parseMessage( uint8_t * payload ){

  String message = converter(payload);

  int cmd_delimiter_index = message.indexOf(' ');
  //USE_SERIAL.println(cmd_delimiter_index);

  String cmd = "Test";

  if( cmd_delimiter_index > 1){
    cmd = message.substring(0,cmd_delimiter_index);
  }else{
    cmd = message;
  }

  //USE_SERIAL.println(cmd);
    if(cmd.equals("TALLY-LOCK")){
      String id = message.substring(cmd.length());
      if(id.toInt() == 1){
        tally_locked = true;
        tally_color = yellow;
      }else{
        tally_locked = false;
        tally_color = gray;
      }
    }else if(cmd.equals("TALLY-PGM") || cmd.equals("TALLY-PVW")){
    hb_until = millis() + HB_MS;
    String id = message.substring(cmd.length());
    //id = id.substring(0,id.indexOf(' '));
    USE_SERIAL.println(id);
    if(cmd.equals("TALLY-PGM")){
      trs = pgm;
      pgm = id.toInt();
    }
    if(cmd.equals("TALLY-PVW")){
      pvw = id.toInt();
    }

    // issue 1587: id 0 = no number assigned (a new ESP32-S3, all DIP switches off): never on air,
    // although "0" is also the relay's "no camera"
    if( tally_id != 0 && pgm == tally_id ){
      tally_color = red;
    }else if( tally_id != 0 && pvw == tally_id ){
      tally_color = green;
    }else{
      tally_color = gray;
    }

  }else if(cmd.equals("SET-ID-OF")){
    setIdOf(message.substring(cmd.length() + 1).c_str(), millis());
  }else if(cmd.equals("TALLY-TRS")){
    if( tally_id != 0 && (pgm == tally_id || pvw == tally_id || trs == tally_id) ){
      tally_color = red;
    }
  }else if(cmd.equals("SET-LUMINANCE")){
    String data = message.substring(cmd.length());
    luminance = data.toInt();
      if( luminance < LUMI_MIN ){
        luminance = LUMI_MIN;
      }else if( luminance > 255 ){
        luminance = 255;
      }
      USE_SERIAL.println(luminance);
      signal_color = 1; // redrawn at the new (capped) brightness by the next loop()
      lumi_dirty = true; // stored by saveLuminance() LUMI_SAVE_MS after the last change
      lumi_changed = millis();
  }

}

void setup() {
#if !defined(ESP8266)
  // issue 1587 v9 (owner 11.12.2026: "po tvojom nahrati nezacne tallycko bezat ale musim ho odpojit
  // pripojit"): the reset esptool does after a flash -- and a cambox update -- comes from the USB
  // peripheral, not a power-on; the program ran, but the matrix stayed frozen until a power cycle. One
  // software restart resets the peripherals, so the LEDs start clean (it reports ESP_RST_SW, no loop).
  esp_reset_reason_t boot_reset = esp_reset_reason();
  if (boot_reset == ESP_RST_USB || boot_reset == ESP_RST_JTAG) esp_restart();
#endif
#if defined(BUTTON_PIN)
  pinMode(BUTTON_PIN, INPUT_PULLUP);
#endif
#if defined(LED_LOW_PIN)
  // v15 (tally#2, the friend's board_led_off): GPIO7 is the board's own WS2812. Holding the pin low does
  // not turn off a WS2812 that already latched a colour (an older firmware, or noise at power-on): send
  // it one black frame first, then hold the pin low (pinMode releases the RMT channel).
  rgbLedWrite(LED_LOW_PIN, 0, 0, 0);
  pinMode(LED_LOW_PIN, OUTPUT);
  digitalWrite(LED_LOW_PIN, LOW);
#endif
  pixels.begin(); // INITIALIZE NeoPixel pixel object (REQUIRED)

	USE_SERIAL.begin(115200);
#if !defined(ESP8266)
  // issue 1587 v8: the CPU stays at 240 MHz -- at 80 MHz with the WiFi on, the 64-pixel stream (refilled
  // by interrupt) came out corrupted on board B: scrambled glyphs at full brightness
  // issue 1587: on a charger nobody reads the USB port; the log must never block the loop
  USE_SERIAL.setTxTimeoutMs(0);
#endif
  delay(500); //Waiting for serial

  // initialize EEPROM with predefined size
  EEPROM.begin(EEPROM_SIZE);

  // read the last LED state from flash memory
  if( EEPROM.read(EE_LUMI) > 5 ){
    luminance = EEPROM.read(EE_LUMI);
  }
  loadWifi();
  loadOta();
  loadLetter();

  doSignal(white, R_DOT); //power on

	USE_SERIAL.setDebugOutput(false);

	USE_SERIAL.println();
	USE_SERIAL.println();
	USE_SERIAL.println();

#if HAS_DIP
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, HIGH); //Powerpack keepalive internal led //this is not needed, becayse i dont use whole off (my black is single gray)

  pinMode(SW_1, INPUT_PULLUP); //NO INPUT_PULLUP on wemos D1 //PULLED hardway by 10k resistor
  pinMode(SW_2, INPUT_PULLUP);
  pinMode(SW_3, INPUT_PULLUP);
  pinMode(SW_4, INPUT_PULLUP);


  delay(1000); //human reaction to power on

  if( digitalRead(SW_1) == LOW ){
      tally_id += 1;
  }

  if( digitalRead(SW_2) == LOW ){
      tally_id += 2;
  }

  if( digitalRead(SW_3) == LOW ){
      tally_id += 3;
  }

  if( digitalRead(SW_4) == LOW ){
      tally_id += 4;
  }
#else
  // issue 1587: the stored SET-ID of the last cambox this light was plugged into
  if (EEPROM.read(EE_ID_MAGIC) == ID_MAGIC && EEPROM.read(EE_ID) >= 1 && EEPROM.read(EE_ID) <= 99) {
    tally_id = EEPROM.read(EE_ID);
    id_from_store = true;
  }
#endif

  boot_id = tally_id;
  startBlink(); // the id (red blinks / the number), non-blocking: loop() runs it

    USE_SERIAL.print( "TALLY ID: " ); USE_SERIAL.println( tally_id );
#if !defined(ESP8266)
    USE_SERIAL.printf("[boot] reset=%d (1 power-on, 3 software, 21 USB)\n", (int)boot_reset);
#endif
    reportVersion();
    //strcpy(watch_id, id.c_str());

    WiFi.persistent(false); // issue 1578: never write the credentials to flash on every boot
#if defined(ESP8266)
    WiFi.mode(WIFI_STA); // the default hostname exists once the station mode is set
    USE_SERIAL.printf("Default hostname: %s\n", WiFi.hostname().c_str());
    base_hostname = WiFi.hostname();
#else
    base_hostname = espHostBase();
#endif
    hostname = base_hostname + "-" + tally_id;
    USE_SERIAL.printf("New hostname: %s\n", hostname.c_str());
    wifiStation();

	//WiFi.disconnect();
	// issue 1578: no blocking wait for WiFi: a light on USB works without it; loop() shows blue

	// server address, port and URL
	webSocket.begin(HOST, PORT, "/");

	// event handler
	webSocket.onEvent(webSocketEvent);

	// use HTTP Basic Authorization this is optional remove if not needed
	//webSocket.setAuthorization("user", "Password");

	// try ever 5000 again if connection has failed
	webSocket.setReconnectInterval(5000);

  // start heartbeat (optional)
  // ping server every 10000 ms, again after 8000 ms without a pong; 0 = the library never disconnects on
  // late pongs: with 3000 ms x 2 (before v18) a WiFi stall of seconds cut a working connection (tally#1).
  // loop() gives a silent relay up (tally_relay_silent)
  webSocket.enableHeartbeat(10000, 8000, 0);

}

unsigned long lastLinkLog = 0;

// tally#1 (v12): a weak link looks for a stronger AP of the same WiFi. Never while this light shows
// program or preview (a roam drops the link for seconds), at most once a minute, and 10 min after a scan
// found nothing better (each scan leaves the channel for seconds) -- review 15.12.2026.
#define ROAM_SCAN_EVERY_MS 60000
#define ROAM_STAY_BACKOFF_MS 600000
#define ROAM_SCAN_TIMEOUT_MS 15000
#define ROAM_UNPIN_AFTER_MS 15000
#define ROAM_MAX_APS 16
unsigned long last_roam_scan = 0;
unsigned long roam_wait_ms = ROAM_SCAN_EVERY_MS;
bool roam_scanning = false;
unsigned long roam_pinned_at = 0; // a roam's begin() with a BSSID pins the station to that AP
bool roam_pinned = false;

bool onAir() {
  return tally_id != 0 && (pgm == tally_id || pvw == tally_id);
}

void roamCheck(unsigned long now) {
  if (!roam_scanning) {
    // tally#9: never while USB is active either: the radio goes off 10 s later, and an ESP8266 scan cut by
    // the radio-off may stay "running" until reboot (no join scan and no roam scan after that)
    if (wifi_off || usbActive(now) || join.scanning || WiFi.status() != WL_CONNECTED || !wifi_ssid[0] || onAir()) return;
    int rssi = (int)WiFi.RSSI();
    if (rssi == 0 || rssi >= TALLY_ROAM_WEAK_DBM) return;
    if (last_roam_scan != 0 && (unsigned long)(now - last_roam_scan) < roam_wait_ms) return;
    last_roam_scan = now;
    roam_wait_ms = ROAM_SCAN_EVERY_MS;
    USE_SERIAL.printf("[roam] t=%lus rssi=%d is weak: scanning for a stronger AP\n", now / 1000, rssi);
    WiFi.scanNetworks(true); // async: the loop keeps running
    roam_scanning = true;
    return;
  }
  // ESP8266: a radio switched off mid-scan may never report the scan done
  if (wifi_off || (unsigned long)(now - last_roam_scan) > ROAM_SCAN_TIMEOUT_MS) {
    USE_SERIAL.printf("[roam] scan dropped (%s)\n", wifi_off ? "radio off" : "no result in 15 s");
    WiFi.scanDelete();
    roam_scanning = false;
    return;
  }
  int n = WiFi.scanComplete();
  if (n == -1) return; // still scanning
  roam_scanning = false;
  if (n < 0) {
    USE_SERIAL.printf("[roam] scan failed (%d)\n", n);
    return;
  }
  if (WiFi.status() != WL_CONNECTED || onAir()) { // the link fell, or the camera went on air meanwhile
    WiFi.scanDelete();
    return;
  }
  const uint8_t *now_bssid = WiFi.BSSID();
  if (now_bssid == NULL) {
    WiFi.scanDelete();
    return;
  }
  uint8_t cur[6];
  memcpy(cur, now_bssid, 6);
  // the whole scan, only this light's WiFi kept (a venue has more networks than ROAM_MAX_APS)
  String ssid(wifi_ssid);
  int count = 0;
  int rssis[ROAM_MAX_APS];
  uint8_t bssids[ROAM_MAX_APS * 6];
  uint8_t same[ROAM_MAX_APS];
  int32_t chans[ROAM_MAX_APS];
  for (int i = 0; i < n && count < ROAM_MAX_APS; i++) {
    if (WiFi.SSID(i) != ssid) continue;
    rssis[count] = (int)WiFi.RSSI(i);
    memcpy(bssids + 6 * count, WiFi.BSSID(i), 6);
    same[count] = 1;
    chans[count] = WiFi.channel(i);
    count++;
  }
  WiFi.scanDelete();
  int cur_rssi = (int)WiFi.RSSI();
  int pick = tally_roam_pick(cur_rssi, cur, count, rssis, bssids, same);
  if (pick < 0) {
    roam_wait_ms = ROAM_STAY_BACKOFF_MS;
    USE_SERIAL.printf("[roam] staying at rssi=%d: no AP of this WiFi %d dB stronger (%d of %d seen); next "
                      "scan in 10 min\n", cur_rssi, TALLY_ROAM_MARGIN_DB, count, n);
    return;
  }
  int32_t ch = chans[pick];
  uint8_t target[6];
  memcpy(target, bssids + 6 * pick, 6);
  USE_SERIAL.printf("[roam] moving rssi=%d -> %d to %02x:%02x:%02x:%02x:%02x:%02x ch=%d\n", cur_rssi, rssis[pick],
                    target[0], target[1], target[2], target[3], target[4], target[5], (int)ch);
  WiFi.disconnect(); // like SET-WIFI: begin() alone may keep the live association
  WiFi.begin(wifi_ssid, wifi_pass, ch, target);
  roam_pinned = true;
  roam_pinned_at = now;
}

// tally#1 (v12): a roam pins the station to one AP; auto-reconnect then never tries another. 15 s without
// a link after a roam (the AP rejected the join, rebooted, or the camera walked away): join the WiFi
// without a BSSID again. A connected light keeps the pin until its next drop, then this frees it.
void roamUnpin(unsigned long now) {
  if (!roam_pinned || wifi_off) return;
  if (WiFi.status() == WL_CONNECTED) {
    roam_pinned_at = now;
    return;
  }
  if ((unsigned long)(now - roam_pinned_at) < ROAM_UNPIN_AFTER_MS) return;
  USE_SERIAL.printf("[roam] no link 15 s after a roam: joining %s on any AP again\n", wifi_ssid);
  roam_pinned = false;
  WiFi.disconnect();
  WiFi.begin(wifi_ssid, wifi_pass);
  tally_join_begun(&join, now); // tally#9: its own TALLY_JOIN_TRY_MS before another network is tried
}

// tally#9 (v16): join stored network k (unpinned: any AP of it)
void joinNet(int k, unsigned long now) {
  useNet(k);
  roam_pinned = false;
  WiFi.disconnect();
  WiFi.begin(wifi_ssid, wifi_pass);
  tally_join_begun(&join, now);
  USE_SERIAL.printf("[wifi] t=%lus joining %s (network %d of %d stored, %d failed tries)\n", now / 1000, wifi_ssid,
                    net_cur + 1, nets_n, (int)net_fails[net_cur]);
}

// tally#9 (v16): carries out tally_join_step (the timer, host-tested): TALLY_JOIN_TRY_MS without a link =
// a failed try; with 2+ networks stored an async scan, then tally_nets_pick = the stored networks the scan
// saw, fewest failed tries, then the most recent (nothing seen / no scan result: all of them). Never while
// the radio is off; no new scan while USB is active (the radio goes off soon) or a roam scan runs.
void joinCheck(bool usb_active, unsigned long now) {
  bool scanning = join.scanning;
  int scan_n = scanning ? WiFi.scanComplete() : -2;
  unsigned act = tally_join_step(&join, (uint32_t)now, wifi_off || nets_n == 0, WiFi.status() == WL_CONNECTED,
                                 usb_active || roam_scanning, nets_n, scan_n);
  if (act & TALLY_JOIN_CANCEL_SCAN) WiFi.scanDelete();
  if (act & TALLY_JOIN_LINKED) {
    net_fails[net_cur] = 0;
    USE_SERIAL.printf("[wifi] t=%lus linked on %s (network %d of %d stored) rssi=%d\n", now / 1000, wifi_ssid,
                      net_cur + 1, nets_n, (int)WiFi.RSSI());
  }
  if (act & TALLY_JOIN_FAILED) {
    if (net_fails[net_cur] < 255) net_fails[net_cur]++;
    USE_SERIAL.printf("[wifi] t=%lus no link %u s on %s (network %d of %d): scanning for the stored networks\n",
                      now / 1000, TALLY_JOIN_TRY_MS / 1000, wifi_ssid, net_cur + 1, nets_n);
  }
  if (act & TALLY_JOIN_START_SCAN) {
    WiFi.disconnect(); // a station still trying to join refuses a scan on the ESP32
    WiFi.scanNetworks(true);
  }
  if (act & TALLY_JOIN_PICK) {
    uint8_t seen[TALLY_NETS_MAX] = {0};
    for (int j = 0; j < scan_n; j++) tally_nets_mark_seen(nets, nets_n, WiFi.SSID(j).c_str(), seen);
    WiFi.scanDelete();
    int pick = tally_nets_pick(nets_n, net_fails, scan_n >= 0 ? seen : NULL);
    if (scan_n < 0) {
      USE_SERIAL.printf("[wifi] scan %s: choosing without it\n", scan_n == -1 ? "timed out" : "failed");
    } else if (pick < 0) {
      USE_SERIAL.printf("[wifi] none of the %d stored networks among %d APs in the scan: trying them anyway\n",
                        nets_n, scan_n);
      pick = tally_nets_pick(nets_n, net_fails, NULL);
    }
    joinNet(pick, now);
  }
}

// tally#2 (v12): the S3's brightness cap follows the chip temperature; a step change is logged and redrawn
void heatGuard(float temp_c) {
#if LED_MATRIX
  int step = tally_heat_step_next(heat_step, temp_c); // hysteresis: no pumping around 70 / 80 C
  if (step == heat_step) return;
  heat_step = step;
  heat_cap = tally_heat_cap_at(BRIGHTNESS_CAP, step);
  USE_SERIAL.printf("[heat] temp=%.0f C: brightness cap %d of 255 (%s)\n", temp_c, (int)heat_cap,
                    step == 0 ? "cool" : step == 1 ? "warm, halved" : "hot, a quarter");
  signal_color = 1; // not a real colour: redrawn at the new brightness
#else
  (void)temp_c;
#endif
}

// tally#1 + tally#2 (v12): the link quality (and the S3's chip temperature) to the relay every 10 s, so
// strih-tally shows them for a light on WiFi without a USB cable
void sendLink(float temp_c) {
  if (!io_status) return;
#if LED_MATRIX
  String text = "LINK rssi=" + String((int)WiFi.RSSI()) + " temp=" + String((int)(temp_c + 0.5f));
#else
  (void)temp_c;
  String text = "LINK rssi=" + String((int)WiFi.RSSI());
#endif
  webSocket.sendTXT(text);
}

#if defined(BUTTON_PIN)
// tally#2 (v14): a light without a cambox gets its number from its button (tally_button.h). A cambox that
// drives the light keeps its own number, like SET-ID-OF.
tally_button button = {};
// v15: a new brightness is shown in yellow on every LED for LUMI_SHOW_MS
#define LUMI_SHOW_MS 1500
unsigned long lumi_show_until = 0;
void readButton(bool usb_active, unsigned long now) {
  switch (tally_button_step(&button, digitalRead(BUTTON_PIN) == LOW, (uint32_t)now)) {
    case TALLY_BTN_SHOW:
      USE_SERIAL.printf("[button] hold: number %d\n", tally_id);
      startBlink();
      break;
    case TALLY_BTN_NEXT_ID:
      if (usb_active) {
        USE_SERIAL.printf("[button] number refused: a cambox drives this light over USB\n");
      } else {
        applyId(tally_button_next_id(tally_id), false);
      }
      break;
    case TALLY_BTN_BRIGHTNESS: {
      char cmd[24];
      snprintf(cmd, sizeof cmd, "SET-LUMINANCE %d", tally_button_next_luminance(luminance));
      USE_SERIAL.printf("[button] %s\n", cmd);
      parseMessage((uint8_t *)cmd);
      lumi_show_until = now + LUMI_SHOW_MS;
      break;
    }
    default:
      break;
  }
}
#endif

// v15: SET-LUMINANCE goes to flash LUMI_SAVE_MS after the last change
void saveLuminance(unsigned long now) {
  if (!lumi_dirty || (unsigned long)(now - lumi_changed) < LUMI_SAVE_MS) return;
  lumi_dirty = false;
  EEPROM.write(EE_LUMI, luminance);
  EEPROM.commit();
  USE_SERIAL.printf("[lumi] %d stored\n", luminance);
}

void loop() {
#if !defined(ESP8266)
  delay(2); // issue 1587 v7: yield every pass (the idle task lets the S3 core rest instead of spinning)
#endif

  unsigned long currentMillis = millis();

  readUsb(currentMillis);
  bool usb_active = usbActive(currentMillis);
  if (usb_active != usb_was_active) {
    USE_SERIAL.printf("[src] %s t=%lus\n", usb_active ? "usb" : "wifi", currentMillis / 1000);
    usb_was_active = usb_active;
    if (usb_active) usb_active_since = currentMillis;
  }
  radioFollowUsb(usb_active, currentMillis);
#if defined(BUTTON_PIN)
  readButton(usb_active, currentMillis);
#endif

  // issue 1578: one link line every 10 s (WiFi state, RSSI, WebSocket state)
  if ((unsigned long)(currentMillis - lastLinkLog) >= 10000) {
    lastLinkLog = currentMillis;
#if defined(ESP8266)
    float temp_c = -273.0f; // no sensor on the ESP8266
    USE_SERIAL.printf("[link] t=%lus src=%s wifi=%d rssi=%d ch=%d ws=%d id=%d pgm=%d pvw=%d\n",
                      currentMillis / 1000, usb_active ? "usb" : "wifi", (int)WiFi.status(), (int)WiFi.RSSI(),
                      (int)WiFi.channel(), io_status ? 1 : 0, tally_id, pgm, pvw);
#else
    // issue 1587 v7: the chip temperature, so a thermal change is measured
    float temp_c = temperatureRead();
    USE_SERIAL.printf("[link] t=%lus src=%s wifi=%d rssi=%d ch=%d ws=%d id=%d pgm=%d pvw=%d temp=%.0f\n",
                      currentMillis / 1000, usb_active ? "usb" : "wifi", (int)WiFi.status(), (int)WiFi.RSSI(),
                      (int)WiFi.channel(), io_status ? 1 : 0, tally_id, pgm, pvw, temp_c);
#endif
    heatGuard(temp_c);
    sendLink(temp_c);
  }
  roamCheck(currentMillis);
  roamUnpin(currentMillis);
  joinCheck(usb_active, currentMillis);

	if(WiFi.status() == WL_CONNECTED) {
    webSocket.loop();
    wifi_status = true;
    if (io_status && tally_relay_silent(currentMillis, last_pong_ms, last_frame_ms)) {
      USE_SERIAL.printf("[WSc] nothing from the relay for %d s: connecting again\n", TALLY_RELAY_SILENT_MS / 1000);
      webSocket.disconnect();
    }
    startOta();
    if (ota_started) ArduinoOTA.handle();
  } else {
    webSocket.disconnect();
    wifi_status = false;
  }

  if (updating && (unsigned long)(currentMillis - updating_since) >= UPDATING_MAX_MS) {
    updating = false;
    signal_color = 1; // redraw the real state
    USE_SERIAL.printf("[usb] no flash came after UPDATING: back to normal\n");
  }
  saveLuminance(currentMillis);
  if (updating) return; // violet until the flash resets the chip

#if defined(BUTTON_PIN)
  // v15 (tally#2): while the button is held the LEDs fill toward the 1 s that shows the number
  int fill = tally_button_fill(&button, (uint32_t)currentMillis, NUMPIXELS);
  if (fill > 0) {
    drawDots(white, (fill >= 32) ? 0xFFFFFFFFu : ((1u << fill) - 1));
    return;
  }
#endif

  // issue 1578 v3: the id (power-on, a SET-ID change) is shown before any other state
  if (blink_steps > 0) {
#if LED_MATRIX
    // issue 1587: the letter + number until the window closes, then the plain tally
    if ((long)(currentMillis - blink_next) < 0) {
      drawIdentity(currentMillis, tally_color == gray ? white : tally_color);
      return;
    }
    blink_steps = 0;
    signal_color = 1; // not a real colour: the next state is drawn again
#elif defined(BUTTON_PIN)
    // v15: the number as white dots (tally_id_dots), then the plain tally
    if ((long)(currentMillis - blink_next) < 0) {
      drawDots(white, tally_id_dots(tally_id, NUMPIXELS));
      return;
    }
    blink_steps = 0;
    signal_color = 1; // not a real colour: the next state is drawn again
#else
    if ((long)(currentMillis - blink_next) >= 0) {
      bool on = (blink_steps % 2) == 0;
      if (on) doSignal(red, R_DOT); else doSignal(black);
      blink_next = currentMillis + (on ? 100 : 400);
      blink_steps--;
      if (blink_steps == 0) signal_color = 1; // not a real colour: the next state is drawn again
    }
    return;
#endif
  }

#if defined(BUTTON_PIN)
  // v15: a brightness chosen with the button, in yellow on every LED
  if ((long)(currentMillis - lumi_show_until) < 0) {
    doSignal(yellow);
    return;
  }
#endif

  if( !usb_active && (wifi_status == false || io_status == false || atem_status == false) ){
      uint32_t color = black;
      if( wifi_status == false ){
        color = blue;
      }else if( io_status == false ){
        color = orange;
      }else if( atem_status == false ){
        color = violet;
      }

       // How much time has passed, accounting for rollover with subtraction!
       if ((unsigned long)(currentMillis - previousMillis) >= interval) {
          // It's time to do something!
          //USE_SERIAL.println("Signal");
      if(signal_state){
        interval = 100;
          doSignal(black);
      }else{
        interval = 900;
          doSignal(color, R_DOT); //on
      }
          signal_state = !signal_state;

          // Use the snapshot to set track time until next event
          previousMillis = currentMillis;
       }

       //


    }else{
      if(tally_locked){
        tally_color = yellow;
      }
      // v15: the idle dot, never below its floor, with the heartbeat. No redraw throttle (a 40 ms flash
      // would fall between 50 ms redraws): doSignal draws only a change.
      if( tally_color == gray ){
        bool hb = (long)(currentMillis - hb_until) < 0;
        doSignal(hb ? heartbeat : gray, R_DOT, tally_gray_luminance(luminance));
      }else if( tally_color == green ){
        doSignal(tally_color, R_RING); //o
      }else{
        doSignal(tally_color); //o
      }
    }
}

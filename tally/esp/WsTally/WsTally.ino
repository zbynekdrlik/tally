/*
 * WebSocketClient.ino
 *
 *  Created on: 24.05.2015
 *
 */

#include <Arduino.h>
#include <EEPROM.h>

#include <ESP8266WiFi.h>
#include <ArduinoOTA.h>
//#include <ArduinoJson.h>

#include <WebSocketsClient.h>

#include <Hash.h>

#include <Adafruit_NeoPixel.h>
#ifdef __AVR__
 #include <avr/power.h> // Required for 16 MHz Adafruit Trinket
#endif

// issue 1578: the firmware version a cambox compares against the firmware it carries; bump it on
// every change to this file (tally/esp/FIRMWARE_VERSION holds the same number for the cambox side).
#define FW_VERSION 3

// EEPROM layout: [0] luminance, [1] WIFI_MAGIC when a WiFi is stored, [2..34] SSID, [35..99] password
// (v2), [100] OTA_MAGIC when an OTA password is stored, [101..165] the OTA password (v3, after v2's bytes,
// so a v2 light keeps its WiFi on the update). A firmware update over USB or OTA writes only the app
// region, so all of it survives the update.
#define EEPROM_SIZE 166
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
char wifi_ssid[EE_SSID_MAX + 1] = "";
char wifi_pass[EE_PASS_MAX + 1] = "";

// issue 1578: ONE firmware for both venues. tally.lan is the venue's strih on both routers
// (SNV -> strih-snv, PP -> strih-pp), unicast DNS, no mDNS needed.
#define HOST "tally.lan"
#define PORT 9240 // Enter server port

// issue 1578: the USB port (UART0), so a light on dev1 USB shows its own log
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

#define SW_1 16
#define SW_2 14
#define SW_3 12
#define SW_4 13

#define LED_PIN 0 //14;
#define NUMPIXELS 7 // Popular NeoPixel ring size

//ESP8266WiFiMulti WiFiMulti;
WebSocketsClient webSocket;

Adafruit_NeoPixel pixels(NUMPIXELS, LED_PIN, NEO_GRB + NEO_KHZ800);

bool tally_locked = false;

int luminance = 255; //at full

uint32_t black = pixels.Color(0, 0, 0);
uint32_t gray = pixels.Color(100, 80, 60);
uint32_t red = pixels.Color(255, 0, 0);
uint32_t green = pixels.Color(0, 255, 0);
uint32_t blue = pixels.Color(0, 0, 255);
uint32_t orange = pixels.Color(255, 100, 0);
uint32_t white = pixels.Color(255, 255, 255);
uint32_t violet = pixels.Color(255, 0, 250);
uint32_t pink = pixels.Color(255,190,200);
uint32_t yellow = pixels.Color(255, 200, 0);

int tally_id = 0;
// issue 1578 v3: the DIP switches give the id at power-on; a cambox overrides it with "SET-ID <n>" over
// USB (its camera number). The override lives in RAM only: the next power-on counts the DIP switches
// again until a cambox assigns, so a hand light moved off a cambox never keeps a stale number.
int dip_id = 0;
bool id_from_usb = false;
// a non-blocking red blink of the id (power-on, and whenever SET-ID changes it)
int blink_steps = 0;
unsigned long blink_next = 0;

bool io_status = false;
bool wifi_status = false;
bool atem_status = true; //not handled for now

int pgm = 0;
int pvw = 0;
int trs = 0;

uint32_t signal_color = black;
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

void doSignal(uint32_t color, int start_led = 0, int end_led = NUMPIXELS, float koef = 1){
  if( color == signal_color ){
    return;
  }
  //fill strip with same color from start to end, others pins stay untouched
  pixels.fill(black, 0, NUMPIXELS); //reset tp full black
  pixels.fill(color, start_led, end_led);
  //set luminance of whole strip // WARNING CAN BE LOSS by using lower value without reseting the color to the full bright
  pixels.setBrightness(luminance);
  //
  int lumi = round(luminance * koef);
  if( lumi < 50 ){
    lumi = 50;  
  }else if( lumi > 255 ){
    lumi = 255;  
  }
  //
  pixels.setBrightness(lumi);
  
  //send defined pattern to the led strip
  pixels.show(); 
  signal_color = color; //set last
}

bool usbActive(unsigned long now) {
  return usb_seen && (unsigned long)(now - usb_last) < USB_TIMEOUT_MS;
}

void parseMessage( uint8_t * payload );

// issue 1578: the WiFi in use: EEPROM when stored there, else the compiled-in default (dev builds).
void loadWifi() {
  if (EEPROM.read(EE_WIFI_MAGIC) == WIFI_MAGIC) {
    for (int i = 0; i < EE_SSID_MAX; i++) wifi_ssid[i] = (char)EEPROM.read(EE_SSID + i);
    for (int i = 0; i < EE_PASS_MAX; i++) wifi_pass[i] = (char)EEPROM.read(EE_PASS + i);
    wifi_ssid[EE_SSID_MAX] = 0;
    wifi_pass[EE_PASS_MAX] = 0;
  } else {
    strncpy(wifi_ssid, WIFI_SSID, EE_SSID_MAX);
    strncpy(wifi_pass, WIFI_PASS, EE_PASS_MAX);
  }
}

const char *idSource() { return id_from_usb ? "usb" : "dip"; }

void reportVersion() {
  USE_SERIAL.printf("VERSION %d wifi=%s id=%d src=%s ota=%s\n", FW_VERSION, wifi_ssid[0] ? "set" : "none",
                    tally_id, idSource(), ota_pass[0] ? "set" : "none");
}

// The JOIN the strih relay logs and lists: the hostname, then id / source / firmware version as
// key=value fields (strih_tally.py splits them; an older relay keeps the whole text as the name).
String joinText() {
  return "JOIN " + hostname + " id=" + String(tally_id) + " src=" + idSource() + " fw=" + String(FW_VERSION);
}

void startBlink() {
  blink_steps = tally_id * 2;
  blink_next = millis();
}

// "SET-ID <n>" (USB only): the cambox's camera number, RAM only. A change blinks the new id in red,
// renames the WiFi hostname and re-JOINs the relay, so strih-tally lists the new number at once.
void setId(const char *arg) {
  int n = atoi(arg);
  if (n < 1 || n > 99) {
    USE_SERIAL.printf("ID-SET refused (want SET-ID <1..99>)\n");
    return;
  }
  bool changed = (n != tally_id) || !id_from_usb;
  id_from_usb = true;
  if (!changed) return; // the cambox re-sends it every ~10 s: quiet unless it changes
  USE_SERIAL.printf("ID-SET %d (was %d, dip %d)\n", n, tally_id, dip_id);
  tally_id = n;
  hostname = base_hostname + "-" + tally_id;
  WiFi.hostname(hostname);
  startBlink();
  if (io_status) {
    String message = joinText();
    webSocket.sendTXT(message);
  }
  reportVersion();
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
  // before eboot copies it at the reboot, so a cut during the download keeps the old firmware.
  ArduinoOTA.onStart([]() { USE_SERIAL.printf("[ota] start\n"); doSignal(violet); });
  ArduinoOTA.onProgress([](unsigned int done, unsigned int total) {
    unsigned int step = total ? (done * 20u) / total : 0;
    doSignal((step % 2) ? black : violet);
  });
  ArduinoOTA.onEnd([]() { USE_SERIAL.printf("[ota] end, rebooting\n"); });
  ArduinoOTA.onError([](ota_error_t e) { USE_SERIAL.printf("[ota] error %u\n", (unsigned)e); });
  ArduinoOTA.begin(false); // no mDNS: strih-tally pushes to the IP its JOIN came from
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
  // an unchanged WiFi costs no EEPROM write and no reconnect (a sender may repeat it)
  if (EEPROM.read(EE_WIFI_MAGIC) == WIFI_MAGIC && strlen(wifi_ssid) == sl && strncmp(wifi_ssid, arg, sl) == 0 &&
      strlen(wifi_pass) == pl && strncmp(wifi_pass, tab + 1, pl) == 0) {
    USE_SERIAL.printf("WIFI-SET ok (unchanged)\n");
    reportVersion();
    return;
  }
  for (int i = 0; i < EE_SSID_MAX; i++) EEPROM.write(EE_SSID + i, i < (int)sl ? arg[i] : 0);
  for (int i = 0; i < EE_PASS_MAX; i++) EEPROM.write(EE_PASS + i, i < (int)pl ? tab[1 + i] : 0);
  EEPROM.write(EE_WIFI_MAGIC, WIFI_MAGIC);
  EEPROM.commit();
  loadWifi();
  USE_SERIAL.printf("WIFI-SET ok ssid=%s\n", wifi_ssid);
  reportVersion();
  WiFi.disconnect();
  WiFi.begin(wifi_ssid, wifi_pass);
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

void webSocketEvent(WStype_t type, uint8_t * payload, size_t length) {

	switch(type) {
    case WStype_ERROR:
      USE_SERIAL.printf("[WSc] Error!!!\n");
      break;
		case WStype_DISCONNECTED:
			USE_SERIAL.printf("[WSc] Disconnected! t=%lus rssi=%d\n", millis() / 1000, WiFi.RSSI());
      io_status = false;
			break;
		case WStype_CONNECTED: {
			USE_SERIAL.printf("[WSc] Connected to url: %s t=%lus rssi=%d\n", payload, millis() / 1000, WiFi.RSSI());
      io_status = true;
      doSignal(white,0,1);
			// send message to server when Connected
      String message = joinText();
			webSocket.sendTXT(message);
		}
			break;
		case WStype_TEXT:
			USE_SERIAL.printf("[WSc] get text: %s\n", payload);
      //String message = (char*)payload;
      if (usbActive(millis())) {
        USE_SERIAL.printf("[WSc] ignored (USB is the active source)\n");
      } else {
        parseMessage(payload);
      }
			break;
		case WStype_BIN:
			USE_SERIAL.printf("[WSc] get binary length: %u\n", length);
			//hexdump(payload, length);
			break;
    case WStype_PING:
      // pong will be send automatically
      //USE_SERIAL.printf("[WSc] get ping\n");
      break;
    case WStype_PONG:
      // answer to a ping we send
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

    if( pgm == tally_id ){
      tally_color = red;
    }else if( pvw == tally_id ){
      tally_color = green;
    }else{
      tally_color = gray;
    }

  }else if(cmd.equals("TALLY-TRS")){
    if( pgm == tally_id || pvw == tally_id || trs == tally_id){
      tally_color = red;
    }
  }else if(cmd.equals("SET-LUMINANCE")){
    String data = message.substring(cmd.length());
    luminance = data.toInt();
      if( luminance < 50 ){
        luminance = 50;  
      }else if( luminance > 255 ){
        luminance = 255;  
      }
      USE_SERIAL.println(luminance);
      pixels.setBrightness(luminance);
      pixels.show(); // light up
      EEPROM.write(EE_LUMI, luminance);
      EEPROM.commit();
  }
  
}
  
void setup() {
  pixels.begin(); // INITIALIZE NeoPixel pixel object (REQUIRED)

	USE_SERIAL.begin(115200); delay(500); //Waiting for serial

  // initialize EEPROM with predefined size
  EEPROM.begin(EEPROM_SIZE);

  // read the last LED state from flash memory
  if( EEPROM.read(EE_LUMI) > 5 ){
    luminance = EEPROM.read(EE_LUMI);
  }
  loadWifi();
  loadOta();

  doSignal(white,0,1); //power on

	USE_SERIAL.setDebugOutput(false);

	USE_SERIAL.println();
	USE_SERIAL.println();
	USE_SERIAL.println();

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

  dip_id = tally_id;
  startBlink(); // the id in red, non-blocking: loop() runs it

    USE_SERIAL.print( "TALLY ID: " ); USE_SERIAL.println( tally_id );
    reportVersion();
    //strcpy(watch_id, id.c_str());

    WiFi.persistent(false); // issue 1578: never write the credentials to flash on every boot
    WiFi.mode(WIFI_STA); //SET STATION MODE // wifi simple client to avoid switching between modes
    WiFi.setSleepMode(WIFI_NONE_SLEEP); // issue 1578: modem sleep drops frames + pongs on a busy AP
    WiFi.setAutoReconnect(true);
  
    //Get Default Hostname
    USE_SERIAL.printf("Default hostname: %s\n", WiFi.hostname().c_str());
  
    //Set new hostname
    base_hostname = WiFi.hostname();
    hostname = base_hostname + "-" + tally_id;

    //String hostname = WiFi.hostname() + "-" + tally_id;
    WiFi.hostname(hostname);
  
    //Get Current Hostname
    USE_SERIAL.printf("New hostname: %s\n", WiFi.hostname().c_str());

	if (wifi_ssid[0]) WiFi.begin(wifi_ssid, wifi_pass); // none stored: USB only until SET-WIFI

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
  // ping server every 15000 ms
  // expect pong from server within 3000 ms
  // consider connection disconnected if pong is not received 2 times
  webSocket.enableHeartbeat(15000, 3000, 2);

}

unsigned long lastLinkLog = 0;

void loop() {

  unsigned long currentMillis = millis();

  readUsb(currentMillis);
  bool usb_active = usbActive(currentMillis);
  if (usb_active != usb_was_active) {
    USE_SERIAL.printf("[src] %s t=%lus\n", usb_active ? "usb" : "wifi", currentMillis / 1000);
    usb_was_active = usb_active;
  }

  // issue 1578: one link line every 10 s (WiFi state, RSSI, WebSocket state)
  if ((unsigned long)(currentMillis - lastLinkLog) >= 10000) {
    lastLinkLog = currentMillis;
    USE_SERIAL.printf("[link] t=%lus src=%s wifi=%d rssi=%d ch=%d ws=%d id=%d pgm=%d pvw=%d\n",
                      currentMillis / 1000, usb_active ? "usb" : "wifi", WiFi.status(), WiFi.RSSI(),
                      WiFi.channel(), io_status ? 1 : 0, tally_id, pgm, pvw);
  }

	if(WiFi.status() == WL_CONNECTED) {
    webSocket.loop();
    wifi_status = true;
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
  if (updating) return; // violet until the flash resets the chip

  // issue 1578 v3: the id blink (power-on, a SET-ID change) runs before any other state is shown
  if (blink_steps > 0) {
    if ((long)(currentMillis - blink_next) >= 0) {
      bool on = (blink_steps % 2) == 0;
      if (on) doSignal(red, 0, 1); else doSignal(black);
      blink_next = currentMillis + (on ? 100 : 400);
      blink_steps--;
      if (blink_steps == 0) signal_color = 1; // not a real colour: the next state is drawn again
    }
    return;
  }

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
          doSignal(color,0,1); //on
      }
          signal_state = !signal_state;
    
          // Use the snapshot to set track time until next event
          previousMillis = currentMillis;
       }
    
       //
      
      
    }else{
      // Get snapshot of time
      interval = 0;
      if( tally_color == gray ){
        interval = 50;
      }
      
      if(tally_locked){
        tally_color = yellow;
      }
       // How much time has passed, accounting for rollover with subtraction!
       if ((unsigned long)(currentMillis - previousMillis) >= interval) {
          if( tally_color == gray ){
            doSignal(tally_color,0,1); //o
          }else if( tally_color == green ){
            doSignal(tally_color,1); //o
          }else{
            doSignal(tally_color); //o
          }
          previousMillis = currentMillis;
       }
    }
}

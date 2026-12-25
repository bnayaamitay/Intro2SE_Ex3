// ESP32 Smart Elevator Dispatcher
// ---------------------------------
// Receives the class-contract JSON messages (config, Request, ElevatorState) from the
// PC simulator over WiFi (TCP, one JSON per line - see docs/06_protocol_and_esp32.md), keeps a
// digital twin of the building (src/twin.cpp) and answers every Request with a
// Response chosen by Marginal-Cost Insertion (src/planner.cpp).
// The same protocol is also available on the USB serial port (115200 baud).
//
// WiFi (src/wifi_ctl.cpp, driven from loop() without blocking):
//   boot order: "force AP" flag > credentials saved in NVS > secrets.h (WIFI_SSID) > own access point.
//   The PC simulator can change this at run time with WIFI SET / WIFI AP / WIFI CLEAR / WIFI? over
//   USB serial or TCP, so no re-flashing is needed on a new network. WIFI SCAN lists the networks the board sees
//   (async, 2-4 s, works in AP mode too: the hotspot stays up; the reply comes when the scan is done).
//   Own access point: SSID "SmartElevator-ESP32", password "elevator123", IP 192.168.4.1, port 5005.
//   mDNS: smartelevator.local (service _elevator._tcp, port 5005) in both modes.
//
// One TCP client at a time: a second one gets "ERR busy", unless the first has been silent for 8 s.
// Board: any ESP32 dev module (PlatformIO env esp32dev) or ESP32-C6 (env esp32c6), Arduino-ESP32 core 2.x-4.x.

#include <ESPmDNS.h>
#include <Preferences.h>
#include <WiFi.h>

#include "src/protocol.h"
#include "src/wifi_ctl.h"

#if __has_include("secrets.h")
#include "secrets.h"
#endif

#ifndef TCP_PORT
#define TCP_PORT 5005
#endif
#ifndef AP_SSID
#define AP_SSID "SmartElevator-ESP32"
#define AP_PASSWORD "elevator123"
#endif
#ifndef LED_PIN
#define LED_PIN 2
#endif

// One shared input line buffer (TCP client or, when none is connected, USB serial).
// A compact contract config line for 16 cars is ~4-5 KB. Not named LINE_MAX: newer
// ESP32 toolchains define that macro in limits.h.
static const size_t LINE_BUF_SIZE = 6144;
static char lineBuf[LINE_BUF_SIZE];
static size_t lineLen = 0;
// While a TCP client owns lineBuf, USB serial only accepts short management lines (PING, STATS, WIFI*).
static const size_t MGMT_BUF_SIZE = 512;
static char mgmtBuf[MGMT_BUF_SIZE];
static size_t mgmtLen = 0;
static char reply[512];
static const uint32_t CLIENT_IDLE_MS = 8000;

static sed::ProtocolHandler handler;  // twin + planner + JSON pool: ~52 KB static (see docs/06), no heap
WiFiServer server(TCP_PORT);
WiFiClient client;
static uint32_t lastClientRx = 0;

static uint32_t micros_now() { return (uint32_t)micros(); }

// ---- WiFi hardware interface for sed::WifiCtl -----------------------------------------------------
struct EspWifiHal : sed::WifiHal {
  Preferences prefs;
  bool apUp = false;
  uint32_t millis() override { return ::millis(); }
  bool loadCreds(char* ssid, char* pass) override {
    prefs.begin("wifi", true);
    String s = prefs.getString("ssid", ""), p = prefs.getString("pass", "");
    prefs.end();
    if (s.length() == 0) return false;
    snprintf(ssid, sed::WIFI_SSID_MAX + 1, "%s", s.c_str());
    snprintf(pass, sed::WIFI_PASS_MAX + 1, "%s", p.c_str());
    return true;
  }
  void saveCreds(const char* ssid, const char* pass) override {
    prefs.begin("wifi", false);
    prefs.putString("ssid", ssid);
    prefs.putString("pass", pass);
    prefs.end();
  }
  void clearCreds() override {
    prefs.begin("wifi", false);
    prefs.remove("ssid");
    prefs.remove("pass");
    prefs.end();
  }
  bool loadForceAp() override {
    prefs.begin("wifi", true);
    bool on = prefs.getBool("forceAp", false);
    prefs.end();
    return on;
  }
  void saveForceAp(bool on) override {
    prefs.begin("wifi", false);
    prefs.putBool("forceAp", on);
    prefs.end();
  }
  bool headerCreds(const char** ssid, const char** pass) override {
#ifdef WIFI_SSID
    *ssid = WIFI_SSID;
    *pass = WIFI_PASSWORD;
    return true;
#else
    (void)ssid; (void)pass;
    return false;
#endif
  }
  void staDisconnect() override {
    WiFi.mode(WIFI_STA);
    WiFi.disconnect();
    apUp = false;
  }
  void staBegin(const char* ssid, const char* pass) override { WiFi.begin(ssid, pass); }
  bool staConnected() override { return WiFi.status() == WL_CONNECTED; }
  void apStart() override {
    WiFi.disconnect();
    WiFi.mode(WIFI_AP);
    WiFi.softAP(AP_SSID, AP_PASSWORD);
    apUp = true;
  }
  void servicesStart() override {   // TCP clients do not survive a mode change
    client.stop();
    server.begin();
    server.setNoDelay(true);
    MDNS.end();
    if (MDNS.begin("smartelevator")) MDNS.addService("elevator", "tcp", TCP_PORT);
    char addr[20];
    bool ap = apUp;
    ip(addr, sizeof addr, ap);
    Serial.printf("[wifi] %s IP %s port %d (smartelevator.local)\n", ap ? "AP" : "station", addr, TCP_PORT);
  }
  // Scan: async. In AP mode the station side is switched on (AP+STA) so the hotspot stays up; it stays AP+STA
  // until the next mode change (harmless, avoids re-configuring a running hotspot).
  bool scanStart() override {
    if (WiFi.getMode() == WIFI_AP) WiFi.mode(WIFI_AP_STA);
    WiFi.scanDelete();
    return WiFi.scanNetworks(true, false, false, 300) != WIFI_SCAN_FAILED;   // async, no hidden, active, 300 ms/channel
  }
  int scanPoll() override {
    int r = WiFi.scanComplete();
    return r == WIFI_SCAN_RUNNING ? -1 : r < 0 ? -2 : r;
  }
  bool scanGet(int i, sed::ScanEntry* e) override {
    String s = WiFi.SSID(i);
    snprintf(e->ssid, sizeof e->ssid, "%s", s.c_str());
    e->rssi = WiFi.RSSI(i);
    e->ch = WiFi.channel(i);
    switch (WiFi.encryptionType(i)) {
      case WIFI_AUTH_OPEN: e->auth = sed::AUTH_OPEN; break;
      case WIFI_AUTH_WPA_PSK: e->auth = sed::AUTH_WPA; break;
      case WIFI_AUTH_WPA2_PSK:
      case WIFI_AUTH_WPA_WPA2_PSK: e->auth = sed::AUTH_WPA2; break;
      case WIFI_AUTH_WPA3_PSK: e->auth = sed::AUTH_WPA3; break;
      case WIFI_AUTH_WPA2_WPA3_PSK: e->auth = sed::AUTH_WPA2_WPA3; break;
      case WIFI_AUTH_WPA2_ENTERPRISE: e->auth = sed::AUTH_ENTERPRISE; break;
      default: e->auth = sed::AUTH_OTHER; break;
    }
    return true;
  }
  void scanEnd() override { WiFi.scanDelete(); }
  int rssi() override { return WiFi.RSSI(); }
  void ip(char* out, size_t n, bool ap) override {
    snprintf(out, n, "%s", (ap ? WiFi.softAPIP() : WiFi.localIP()).toString().c_str());
  }
};
static EspWifiHal wifiHal;
static sed::WifiCtl wifi(wifiHal);

// WIFI SCAN answers later (see wifi.pollScanReply in loop()); remember who asked.
static char scanReply[1800];
static bool scanForClient = false;

static void handleLine(char* line, Print& out, bool mgmtOnly) {
  digitalWrite(LED_PIN, HIGH);
  if (wifi.handle(line, reply, sizeof reply)) {
    if (reply[0]) {
      out.print(reply);
      out.print('\n');
    } else {
      scanForClient = &out != &Serial;
    }
  } else if (mgmtOnly && strncmp(line, "PING", 4) != 0 && strncmp(line, "STATS", 5) != 0) {
    out.print("ERR busy\n");   // contract traffic belongs to the TCP client
  } else if (handler.handle(line, reply, sizeof reply, micros_now)) {  // ElevatorState has no reply
    out.print(reply);
    out.print('\n');
  }
  digitalWrite(LED_PIN, LOW);
}

// Accumulate bytes from a stream into `buf`; dispatch on '\n'.
static void pump(Stream& in, Print& out, char* buf, size_t cap, size_t& len, bool mgmtOnly) {
  while (in.available()) {
    char c = (char)in.read();
    if (c == '\n') {
      buf[len] = 0;
      if (len > 0) handleLine(buf, out, mgmtOnly);
      len = 0;
    } else if (len + 1 < cap) {
      buf[len++] = c;
    } else {  // overflow: drop the line
      len = 0;
      out.print("ERR line-too-long\n");
    }
  }
}

static void acceptClient() {
  WiFiClient incoming = server.accept();
  if (!incoming) return;
  bool busy = client && client.connected() && millis() - lastClientRx <= CLIENT_IDLE_MS;
  if (busy) {
    incoming.print("ERR busy\n");
    incoming.stop();
    return;
  }
  if (client) client.stop();   // silent for > 8 s: half-open peer after a WiFi loss
  client = incoming;
  client.setNoDelay(true);
  lineLen = 0;
  lastClientRx = millis();
  Serial.printf("[tcp] client %s connected\n", client.remoteIP().toString().c_str());
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  Serial.begin(115200);
  delay(200);
  Serial.println("\n[boot] Smart Elevator Dispatcher (contract twin + MCI) ready");
  wifi.begin();
}

void loop() {
  wifi.loop();
  if (wifi.pollScanReply(scanReply, sizeof scanReply)) {
    Print* to = scanForClient ? (client && client.connected() ? (Print*)&client : nullptr) : (Print*)&Serial;
    if (to) {
      to->print(scanReply);
      to->print('\n');
    }
  }
  acceptClient();
  static bool lastUseClient = false;   // which source owns lineBuf
  bool useClient = client && client.connected();
  if (useClient != lastUseClient) { lineLen = 0; mgmtLen = 0; lastUseClient = useClient; }  // source switched
  if (useClient) {
    if (client.available()) lastClientRx = millis();
    pump(client, client, lineBuf, LINE_BUF_SIZE, lineLen, false);
    pump(Serial, Serial, mgmtBuf, MGMT_BUF_SIZE, mgmtLen, true);
  } else {
    pump(Serial, Serial, lineBuf, LINE_BUF_SIZE, lineLen, false);
  }

  static uint32_t lastReport = 0;
  if (millis() - lastReport > 10000) {
    lastReport = millis();
    Serial.printf("[stats] requests=%lu corrections=%lu heap=%u\n", (unsigned long)handler.requests(),
                  (unsigned long)handler.twin().corrections, (unsigned)ESP.getFreeHeap());
  }
  delay(1);
}

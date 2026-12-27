// ESP32 Smart Elevator Dispatcher
// ---------------------------------
// Receives the class-contract JSON messages (config, Request, ElevatorState) from the
// PC simulator over WiFi (TCP, one JSON per line - see docs/06_protocol_and_esp32.md), keeps a
// digital twin of the building (src/twin.cpp) and answers every Request with a
// Response chosen by Marginal-Cost Insertion (src/planner.cpp).
// The same protocol is also available on the USB serial port (115200 baud).
//
// WiFi (src/wifi_ctl.cpp, driven from loop() without blocking):
//   The board's own access point is started at power-up and stays up the whole time (AP+STA):
//   SSID "SmartElevator-ESP32", password "elevator123", IP 192.168.4.1, port 5005.
//   No network is stored; networks saved by older firmware are erased. At run time the PC simulator can make the
//   board also join a network (WIFI SET), leave it (WIFI AP), query it (WIFI?) and list the networks the board sees
//   (WIFI SCAN: async, 2-4 s, the reply comes when the scan is done), over TCP or USB serial.
//   mDNS: smartelevator.local (service _elevator._tcp, port 5005).
//
// One TCP client at a time: a second one gets "ERR busy", unless the first has been silent for 8 s.
// Board: any ESP32 dev module (PlatformIO env esp32dev) or ESP32-C6 (env esp32c6), Arduino-ESP32 core 2.x-4.x.

#include <ESPmDNS.h>
#include <Preferences.h>
#include <WiFi.h>
#include <esp_wifi.h>

#include "src/protocol.h"
#include "src/wifi_ctl.h"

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
static bool lineSkip = false;   // dropping the rest of a line that did not fit
// While a TCP client owns lineBuf, USB serial only accepts short management lines (PING, STATS, WIFI*).
static const size_t MGMT_BUF_SIZE = 512;
static char mgmtBuf[MGMT_BUF_SIZE];
static size_t mgmtLen = 0;
static bool mgmtSkip = false;
static char reply[1536];   // fits a SCORES line for 16 cars
static const uint32_t CLIENT_IDLE_MS = 8000;

static sed::ProtocolHandler handler;  // twin + planner + JSON pool: ~51 KB static, plus 8 KB in planner.cpp; no heap
WiFiServer server(TCP_PORT);
WiFiClient client;
static uint32_t lastClientRx = 0;

static uint32_t micros_now() { return (uint32_t)micros(); }

// ---- WiFi hardware interface for sed::WifiCtl -----------------------------------------------------
struct EspWifiHal : sed::WifiHal {
  Preferences prefs;
  bool serverUp = false;
  uint32_t millis() override { return ::millis(); }
  // Networks saved by older firmware (our "wifi" namespace and the WiFi driver's own flash) are erased once.
  void purgeStored() override {
    WiFi.persistent(false);
    prefs.begin("sed", false);
    if (!prefs.getBool("purged", false)) {
      Preferences old;
      old.begin("wifi", false);
      bool cleared = old.clear();
      old.end();
      WiFi.mode(WIFI_STA);   // the driver must be running before it can be restored
      if (esp_wifi_restore() == ESP_OK && cleared) prefs.putBool("purged", true);
    }
    prefs.end();
  }
  void staDisconnect() override { WiFi.disconnect(); }
  void staBegin(const char* ssid, const char* pass) override { WiFi.begin(ssid, pass); }
  bool staConnected() override { return WiFi.status() == WL_CONNECTED; }
  void apStart() override {
    WiFi.persistent(false);
    WiFi.setAutoReconnect(false);
    WiFi.mode(WIFI_AP_STA);
    WiFi.softAP(AP_SSID, AP_PASSWORD);
  }
  void servicesStart() override {   // connected TCP clients are kept
    if (!serverUp) {
      server.begin();
      server.setNoDelay(true);
      serverUp = true;
    }
    MDNS.end();
    if (MDNS.begin("smartelevator")) MDNS.addService("elevator", "tcp", TCP_PORT);
    bool station = staConnected();
    char addr[20];
    ip(addr, sizeof addr, !station);
    Serial.printf("[wifi] %s IP %s port %d (smartelevator.local)\n", station ? "station" : "AP", addr, TCP_PORT);
  }
  // Scan: async. The radio already runs AP+STA, so the hotspot stays up.
  bool scanStart() override {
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
  void scanAbort() override { esp_wifi_scan_stop(); }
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
    if (!sed::ProtocolHandler::looksLikeState(line)) out.print("ERR busy\n");   // contract traffic belongs to the TCP client
  } else {
    if (handler.handle(line, reply, sizeof reply, micros_now)) {  // ElevatorState has no reply
      out.print(reply);
      out.print('\n');
    }
    handler.afterReply(micros_now);   // the answer is on its way; the next line is read after this
  }
  digitalWrite(LED_PIN, LOW);
}

// Accumulate bytes from a stream into `buf`; dispatch on '\n'.
static void pump(Stream& in, Print& out, char* buf, size_t cap, size_t& len, bool& skip, bool mgmtOnly) {
  while (in.available()) {
    char c = (char)in.read();
    if (c == '\n') {
      buf[len] = 0;
      if (len > 0 && !skip) handleLine(buf, out, mgmtOnly);
      len = 0;
      skip = false;
    } else if (skip) {
      continue;
    } else if (len + 1 < cap) {
      buf[len++] = c;
    } else {  // overflow: drop the whole line, answering at most once
      buf[len] = 0;
      if (handler.tooLong(buf, reply, sizeof reply)) {
        out.print(reply);
        out.print('\n');
      }
      len = 0;
      skip = true;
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
  lineSkip = false;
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
  if (useClient != lastUseClient) {
    lineLen = mgmtLen = 0;
    lineSkip = mgmtSkip = false;
    lastUseClient = useClient;
  }  // source switched
  if (useClient) {
    if (client.available()) lastClientRx = millis();
    pump(client, client, lineBuf, LINE_BUF_SIZE, lineLen, lineSkip, false);
    pump(Serial, Serial, mgmtBuf, MGMT_BUF_SIZE, mgmtLen, mgmtSkip, true);
  } else {
    pump(Serial, Serial, lineBuf, LINE_BUF_SIZE, lineLen, lineSkip, false);
  }

  static uint32_t lastReport = 0;
  if (millis() - lastReport > 10000) {
    lastReport = millis();
    Serial.printf("[stats] requests=%lu corrections=%lu heap=%u\n", (unsigned long)handler.requests(),
                  (unsigned long)handler.twin().corrections, (unsigned)ESP.getFreeHeap());
  }
  delay(1);
}

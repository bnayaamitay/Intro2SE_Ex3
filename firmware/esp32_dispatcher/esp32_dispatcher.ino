// ESP32 Smart Elevator Dispatcher
// ---------------------------------
// Receives the class-contract JSON messages (config, Request, ElevatorState) from the
// PC simulator over WiFi (TCP, one JSON per line - see docs/06_protocol_and_esp32.md), keeps a
// digital twin of the building (src/twin.cpp) and answers every Request with a
// Response chosen by Marginal-Cost Insertion (src/planner.cpp).
// The same protocol is also available on the USB serial port (115200 baud).
//
// WiFi: by default the board starts its own access point
//   SSID "SmartElevator-ESP32", password "elevator123", IP 192.168.4.1, port 5005.
// To join an existing network instead, copy secrets.example.h to secrets.h and
// fill in WIFI_SSID / WIFI_PASSWORD (secrets.h is git-ignored).
//
// Board: any ESP32 dev module (PlatformIO env esp32dev) or ESP32-C6 (env esp32c6), Arduino-ESP32 core 2.x-4.x.

#include <WiFi.h>

#include "src/protocol.h"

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
static char reply[256];

static sed::ProtocolHandler handler;  // twin + planner + JSON pool: ~52 KB static (see docs/06), no heap
WiFiServer server(TCP_PORT);
WiFiClient client;

static uint32_t micros_now() { return (uint32_t)micros(); }

static void startWifi() {
#ifdef WIFI_SSID
  WiFi.mode(WIFI_STA);
  Serial.printf("[wifi] connecting to %s", WIFI_SSID);
  // After a board reset the router may still hold the old association and refuse the
  // first attempt, so retry a few times (4 x ~5 s) before falling back to the AP.
  for (int attempt = 0; attempt < 4 && WiFi.status() != WL_CONNECTED; attempt++) {
    WiFi.disconnect();
    delay(1000);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    for (int i = 0; i < 20 && WiFi.status() != WL_CONNECTED; i++) {
      delay(250);
      Serial.print('.');
    }
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    Serial.printf("[wifi] station IP %s port %d\n", WiFi.localIP().toString().c_str(), TCP_PORT);
    return;
  }
  Serial.println("[wifi] station failed, falling back to access point");
#endif
  WiFi.mode(WIFI_AP);
  WiFi.softAP(AP_SSID, AP_PASSWORD);
  Serial.printf("[wifi] AP \"%s\" IP %s port %d\n", AP_SSID, WiFi.softAPIP().toString().c_str(),
                TCP_PORT);
}

static void handleLine(char* line, Print& out) {
  digitalWrite(LED_PIN, HIGH);
  if (handler.handle(line, reply, sizeof reply, micros_now)) {  // ElevatorState has no reply
    out.print(reply);
    out.print('\n');
  }
  digitalWrite(LED_PIN, LOW);
}

// Accumulate bytes from a stream into `buf`; dispatch on '\n'.
static void pump(Stream& in, Print& out, char* buf, size_t& len) {
  while (in.available()) {
    char c = (char)in.read();
    if (c == '\n') {
      buf[len] = 0;
      if (len > 0) handleLine(buf, out);
      len = 0;
    } else if (len + 1 < LINE_BUF_SIZE) {
      buf[len++] = c;
    } else {  // overflow: drop the line
      len = 0;
      out.print("ERR line too long\n");
    }
  }
}

void setup() {
  pinMode(LED_PIN, OUTPUT);
  Serial.begin(115200);
  delay(200);
  Serial.println("\n[boot] Smart Elevator Dispatcher (contract twin + MCI) ready");
  startWifi();
  server.begin();
  server.setNoDelay(true);
}

void loop() {
  if (!client || !client.connected()) {
    WiFiClient incoming = server.available();
    if (incoming) {
      client = incoming;
      client.setNoDelay(true);
      lineLen = 0;
      Serial.printf("[tcp] client %s connected\n", client.remoteIP().toString().c_str());
    }
  }
  static bool lastUseClient = false;   // which source owns lineBuf
  bool useClient = client && client.connected();
  if (useClient != lastUseClient) { lineLen = 0; lastUseClient = useClient; }  // source switched: drop partial line
  if (useClient) pump(client, client, lineBuf, lineLen);
  else pump(Serial, Serial, lineBuf, lineLen);

  static uint32_t lastReport = 0;
  if (millis() - lastReport > 10000) {
    lastReport = millis();
    Serial.printf("[stats] requests=%lu corrections=%lu heap=%u\n", (unsigned long)handler.requests(),
                  (unsigned long)handler.twin().corrections, (unsigned)ESP.getFreeHeap());
  }
  delay(1);
}

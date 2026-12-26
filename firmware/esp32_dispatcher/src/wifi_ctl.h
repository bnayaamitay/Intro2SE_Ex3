// WiFi logic of the board: always-on hotspot, non-blocking join, WIFI* text commands.
// Pure logic behind a hardware interface (WifiHal) so the same code runs on the ESP32 and in the
// host test build (firmware/host/wifi_sim.cpp). See docs/06_protocol_and_esp32.md.
//
// The board's own hotspot is started at power-up and is never switched off; joining another network
// happens next to it (AP+STA). No network is stored: after a power cycle only the hotspot exists.
//
//   WIFI?                         -> WIFI {"mode","state","ssid","ip","rssi","saved","host"}
//   (mode is "sta" while joining or joined, else "ap"; "saved" is always false)
//   (SET / AP / SCAN cancel the re-join the board started after a link loss; ERR busy only for user-started work)
//   WIFI SET {"ssid":..,"pass":..} -> OK WIFI JOINING | ERR bad-ssid | ERR bad-pass | ERR bad-json | ERR busy
//   WIFI AP                       -> OK WIFI AP 192.168.4.1   (leave the joined network)
//   WIFI CLEAR                    -> OK WIFI CLEARED          (accepted, nothing is stored)
//   WIFI SCAN                     -> WIFI SCAN [{"ssid","rssi","ch","auth"},...] | ERR busy | ERR scan-failed
//                                    (deferred: handle() writes an empty reply, pollScanReply() delivers the line
//                                    when the async scan is done; strongest first, one entry per SSID, no hidden)
#pragma once
#include <stddef.h>
#include <stdint.h>

namespace sed {

static const size_t WIFI_SSID_MAX = 32;   // bytes
static const size_t WIFI_PASS_MAX = 63;

static const int WIFI_SCAN_MAX_NETS = 20;       // entries kept (strongest first) and reported at most

enum WifiAuth { AUTH_OPEN, AUTH_WPA, AUTH_WPA2, AUTH_WPA3, AUTH_WPA2_WPA3, AUTH_ENTERPRISE, AUTH_OTHER };

struct ScanEntry {
  char ssid[WIFI_SSID_MAX + 1];
  int rssi;
  int ch;
  WifiAuth auth;
};

struct WifiHal {
  virtual ~WifiHal() {}
  virtual uint32_t millis() = 0;
  virtual void purgeStored() = 0;                              // erase networks saved by older firmware
  virtual void staDisconnect() = 0;
  virtual void staBegin(const char* ssid, const char* pass) = 0;
  virtual bool staConnected() = 0;
  virtual void apStart() = 0;                                  // called once, at power-up
  virtual void servicesStart() = 0;                            // TCP server (once) + (re)start mDNS; keeps clients
  virtual int rssi() = 0;
  virtual void ip(char* out, size_t n, bool ap) = 0;
  // Asynchronous scan.
  virtual bool scanStart() = 0;                                // false: the radio refused
  virtual int scanPoll() = 0;                                  // -1 still running, -2 failed, else number of results
  virtual bool scanGet(int index, ScanEntry* entry) = 0;
  virtual void scanAbort() = 0;                                // stop a scan that did not finish in time
  virtual void scanEnd() = 0;                                  // free the results
};

class WifiCtl {
 public:
  enum Mode { AP, STA };
  enum State { IDLE, JOINING, FAILED };

  explicit WifiCtl(WifiHal& hal) : hal_(hal) {}
  void begin();                                       // erase stored networks, start the hotspot
  void loop();                                        // call often; never blocks
  // True when `line` is a WIFI command; the reply (no newline) is written to `out`.
  bool handle(const char* line, char* out, size_t n);
  // True once when a WIFI SCAN finished (or failed); `out` then holds the full reply line, written by the caller to
  // whoever asked. `n` should be >= 1536 bytes (the list is cut to fit, never broken mid-entry).
  bool pollScanReply(char* out, size_t n);
  Mode mode() const { return mode_; }
  State state() const { return state_; }

 private:
  enum Phase { KICK, PAUSE, WAIT };
  void startJoin(bool userJoin, uint32_t delayMs);
  void stepJoin();
  void leaveNetwork();
  void cancelRejoin();
  void status(char* out, size_t n);
  void finishScan(int count);
  void addScanResult(const ScanEntry& e);

  WifiHal& hal_;
  Mode mode_ = AP;
  State state_ = IDLE;
  bool userJoin_ = false;      // the join under way was asked for by WIFI SET
  Phase phase_ = KICK;
  int attempt_ = 0;
  uint32_t phaseAt_ = 0;       // millis() when the current phase ends
  uint32_t lostAt_ = 0;        // millis() when the STA link was first seen down (0 = up)
  bool pendingLeave_ = false;  // "WIFI AP" replied, the network is left at phaseAt_
  bool joinPending_ = false;   // "WIFI SET" replied, join starts at phaseAt_
  bool scanning_ = false;      // WIFI SCAN running
  bool scanDone_ = false;      // result waiting for pollScanReply()
  bool scanFailed_ = false;
  uint32_t scanAt_ = 0;
  int nNets_ = 0;
  ScanEntry nets_[WIFI_SCAN_MAX_NETS];
  char ssid_[WIFI_SSID_MAX + 1] = {0};
  char pass_[WIFI_PASS_MAX + 1] = {0};
};

}  // namespace sed

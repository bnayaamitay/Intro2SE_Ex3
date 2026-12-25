// Host test harness for WifiCtl: a fake clock, fake NVS and fake radio driven by text commands on stdin.
//   NET <ssid> <pass>        define a reachable network (tab separated fields; tab-separated everywhere)
//   HEADER <ssid> <pass>     compile-time secrets.h credentials
//   BOOT                     (re)create the controller; NVS survives
//   CMD <line>               send a WIFI command, print the reply
//   ADVANCE <ms>             run loop() every 50 ms for that long
//   LINK <0|1>               drop / restore the current station link
//   SCAN <ssid> <rssi> <ch> <auth>  add a network the fake radio sees (auth = ScanEntry::auth number 0..6)
//   SCANMS <ms>              how long a scan takes (default 3000); SCANFAIL <0|1> makes scanStart/poll fail
//   STATE                    print WIFI? and "ap=<0|1> nvs=<ssid or ->" and "services=<n>"
#include <cstdio>
#include <cstring>
#include <iostream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

#include "../esp32_dispatcher/src/wifi_ctl.h"

struct FakeHal : sed::WifiHal {
  uint32_t now = 1000;
  bool nvsHas = false, force = false, hasHeader = false, linkUp = true, connected = false, ap = false;
  std::string nvsSsid, nvsPass, hdrSsid, hdrPass, target;
  std::map<std::string, std::string> nets;
  std::string wantSsid, wantPass;
  int services = 0;
  std::vector<sed::ScanEntry> seen;
  uint32_t scanMs = 3000, scanBegan = 0;
  bool scanning = false, scanFail = false;
  int scanStarts = 0, scanEnds = 0;
  uint32_t millis() override { return now; }
  bool loadCreds(char* s, char* p) override {
    if (!nvsHas) return false;
    strcpy(s, nvsSsid.c_str());
    strcpy(p, nvsPass.c_str());
    return true;
  }
  void saveCreds(const char* s, const char* p) override { nvsHas = true; nvsSsid = s; nvsPass = p; }
  void clearCreds() override { nvsHas = false; nvsSsid.clear(); nvsPass.clear(); }
  bool loadForceAp() override { return force; }
  void saveForceAp(bool on) override { force = on; }
  bool headerCreds(const char** s, const char** p) override {
    if (!hasHeader) return false;
    *s = hdrSsid.c_str();
    *p = hdrPass.c_str();
    return true;
  }
  void staDisconnect() override { connected = false; ap = false; }
  void staBegin(const char* s, const char* p) override { wantSsid = s; wantPass = p; connected = false; ap = false; }
  bool staConnected() override {
    if (!connected && !ap && linkUp) {
      auto it = nets.find(wantSsid);
      connected = it != nets.end() && it->second == wantPass;
    }
    return connected && linkUp;
  }
  void apStart() override { ap = true; connected = false; }
  void servicesStart() override { services++; }
  int rssi() override { return -55; }
  void ip(char* out, size_t n, bool isAp) override { snprintf(out, n, "%s", isAp ? "192.168.4.1" : "192.168.1.50"); }
  bool scanStart() override {
    if (scanFail) return false;
    scanning = true;
    scanBegan = now;
    scanStarts++;
    return true;
  }
  int scanPoll() override {
    if (scanFail) return -2;
    if (now - scanBegan < scanMs) return -1;
    return (int)seen.size();
  }
  bool scanGet(int i, sed::ScanEntry* e) override { *e = seen[(size_t)i]; return true; }
  void scanEnd() override { scanning = false; scanEnds++; }
};

static std::vector<std::string> split(const std::string& s) {
  std::vector<std::string> out;
  std::stringstream ss(s);
  std::string part;
  while (std::getline(ss, part, '\t')) out.push_back(part);
  return out;
}

int main() {
  FakeHal hal;
  sed::WifiCtl* ctl = nullptr;
  char out[512], scanOut[2048];
  std::string line;
  while (std::getline(std::cin, line)) {
    auto f = split(line);
    if (f.empty()) continue;
    if (f[0] == "NET") hal.nets[f[1]] = f.size() > 2 ? f[2] : "";
    else if (f[0] == "HEADER") { hal.hasHeader = true; hal.hdrSsid = f[1]; hal.hdrPass = f.size() > 2 ? f[2] : ""; }
    else if (f[0] == "SCAN") {
      sed::ScanEntry e;
      memset(&e, 0, sizeof e);
      snprintf(e.ssid, sizeof e.ssid, "%s", f[1].c_str());
      e.rssi = std::stoi(f[2]);
      e.ch = std::stoi(f[3]);
      e.auth = (sed::WifiAuth)std::stoi(f[4]);
      hal.seen.push_back(e);
    } else if (f[0] == "SCANMS") hal.scanMs = (uint32_t)std::stoul(f[1]);
    else if (f[0] == "SCANFAIL") hal.scanFail = f[1] == "1";
    else if (f[0] == "BOOT") {
      delete ctl;
      hal.connected = hal.ap = false;
      hal.linkUp = true;
      ctl = new sed::WifiCtl(hal);
      ctl->begin();
    } else if (f[0] == "CMD") {
      if (!ctl->handle(f.size() > 1 ? f[1].c_str() : "", out, sizeof out)) snprintf(out, sizeof out, "NOT-WIFI");
      if (out[0]) std::cout << out << '\n';      // an empty reply is deferred (WIFI SCAN)
      else std::cout << "DEFERRED\n";
    } else if (f[0] == "ADVANCE") {
      for (long left = std::stol(f[1]); left > 0; left -= 50) {
        hal.now += 50;
        ctl->loop();
        if (ctl->pollScanReply(scanOut, sizeof scanOut)) std::cout << scanOut << '\n';
      }
    } else if (f[0] == "LINK") hal.linkUp = f[1] == "1";
    else if (f[0] == "STATE") {
      ctl->handle("WIFI?", out, sizeof out);
      std::cout << out << '\n';
      std::cout << "ap=" << (ctl->mode() == sed::WifiCtl::AP) << " nvs=" << (hal.nvsHas ? hal.nvsSsid : "-")
                << " force=" << hal.force << " services=" << hal.services
                << " scanning=" << hal.scanning << " scanStarts=" << hal.scanStarts << " scanEnds=" << hal.scanEnds << '\n';
    }
    std::cout.flush();
  }
  delete ctl;
  return 0;
}

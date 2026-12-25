#include "wifi_ctl.h"

#include <stdio.h>
#include <string.h>

namespace sed {

static const int JOIN_ATTEMPTS = 4;
static const uint32_t PAUSE_MS = 1000, ATTEMPT_MS = 5000, REPLY_GRACE_MS = 200, LINK_LOST_MS = 3000;
static const uint32_t SCAN_TIMEOUT_MS = 8000;   // an async scan of 13 channels takes 2-4 s
static const char* const HOST_NAME = "smartelevator.local";

static bool startsWith(const char* s, const char* prefix) { return strncmp(s, prefix, strlen(prefix)) == 0; }

static size_t appendUtf8(char* out, size_t pos, size_t cap, uint32_t cp) {
  char tmp[4];
  size_t n;
  if (cp < 0x80) { tmp[0] = (char)cp; n = 1; }
  else if (cp < 0x800) { tmp[0] = (char)(0xC0 | (cp >> 6)); tmp[1] = (char)(0x80 | (cp & 63)); n = 2; }
  else if (cp < 0x10000) {
    tmp[0] = (char)(0xE0 | (cp >> 12)); tmp[1] = (char)(0x80 | ((cp >> 6) & 63)); tmp[2] = (char)(0x80 | (cp & 63)); n = 3;
  } else {
    tmp[0] = (char)(0xF0 | (cp >> 18)); tmp[1] = (char)(0x80 | ((cp >> 12) & 63));
    tmp[2] = (char)(0x80 | ((cp >> 6) & 63)); tmp[3] = (char)(0x80 | (cp & 63)); n = 4;
  }
  if (pos + n >= cap) return cap;   // overflow marker
  memcpy(out + pos, tmp, n);
  return pos + n;
}

static int hex4(const char* p) {
  int v = 0;
  for (int i = 0; i < 4; i++) {
    char c = p[i];
    v <<= 4;
    if (c >= '0' && c <= '9') v |= c - '0';
    else if (c >= 'a' && c <= 'f') v |= c - 'a' + 10;
    else if (c >= 'A' && c <= 'F') v |= c - 'A' + 10;
    else return -1;
  }
  return v;
}

// Decode the JSON string starting after its opening quote into `out`; returns the pointer past the
// closing quote, or nullptr (malformed). A value that does not fit in `cap` bytes (with the terminator) is still
// parsed to its end and returned as `cap - 1` filler bytes, so the caller's length check rejects it.
static const char* readString(const char* p, char* out, size_t cap) {
  size_t pos = 0;
  bool over = false;
  while (*p && *p != '"') {
    uint32_t cp;
    if (*p == '\\') {
      p++;
      switch (*p) {
        case '"': cp = '"'; break;
        case '\\': cp = '\\'; break;
        case '/': cp = '/'; break;
        case 'n': cp = '\n'; break;
        case 't': cp = '\t'; break;
        case 'r': cp = '\r'; break;
        case 'b': cp = '\b'; break;
        case 'f': cp = '\f'; break;
        case 'u': {
          int h = hex4(p + 1);
          if (h < 0) return nullptr;
          p += 4;
          cp = (uint32_t)h;
          if (cp >= 0xD800 && cp < 0xDC00 && p[1] == '\\' && p[2] == 'u') {   // surrogate pair
            int lo = hex4(p + 3);
            if (lo >= 0xDC00 && lo < 0xE000) { cp = 0x10000 + ((cp - 0xD800) << 10) + (uint32_t)(lo - 0xDC00); p += 6; }
          }
          break;
        }
        default: return nullptr;
      }
      p++;
      pos = appendUtf8(out, pos, cap, cp);
    } else if (pos + 1 >= cap) {
      p++;
      pos = cap;
    } else {
      out[pos++] = *p++;
    }
    if (pos >= cap) { over = true; pos = cap - 1; }
  }
  if (*p != '"') return nullptr;
  if (over) memset(out, 'x', cap - 1);
  out[pos] = 0;
  return p + 1;
}

// Parse a flat {"ssid":"..","pass":".."} object. Over-long values come back longer than the limits (the scratch
// buffers are one byte larger), so the caller's size check answers bad-ssid / bad-pass.
static bool parseSet(const char* p, char* ssid, size_t ssidCap, char* pass, size_t passCap) {
  bool haveSsid = false;
  ssid[0] = pass[0] = 0;
  while (*p == ' ') p++;
  if (*p++ != '{') return false;
  for (;;) {
    while (*p == ' ' || *p == ',') p++;
    if (*p == '}') return haveSsid;
    if (*p++ != '"') return false;
    char key[8];
    p = readString(p, key, sizeof key);
    if (!p) return false;
    while (*p == ' ') p++;
    if (*p++ != ':') return false;
    while (*p == ' ') p++;
    if (*p++ != '"') return false;
    if (strcmp(key, "ssid") == 0) { p = readString(p, ssid, ssidCap); haveSsid = true; }
    else if (strcmp(key, "pass") == 0) p = readString(p, pass, passCap);
    else return false;
    if (!p) return false;
  }
}

static void jsonEscape(const char* s, char* out, size_t cap) {
  size_t pos = 0;
  for (; *s && pos + 7 < cap; s++) {
    unsigned char c = (unsigned char)*s;
    if (c == '"' || c == '\\') { out[pos++] = '\\'; out[pos++] = (char)c; }
    else if (c < 0x20) pos += (size_t)snprintf(out + pos, cap - pos, "\\u%04x", c);
    else out[pos++] = (char)c;
  }
  out[pos] = 0;
}

static bool validUtf8(const char* s) {
  const unsigned char* p = (const unsigned char*)s;
  while (*p) {
    int extra = *p < 0x80 ? 0 : (*p & 0xE0) == 0xC0 ? 1 : (*p & 0xF0) == 0xE0 ? 2 : (*p & 0xF8) == 0xF0 ? 3 : -1;
    if (extra < 0 || (extra == 1 && *p < 0xC2)) return false;
    p++;
    for (int i = 0; i < extra; i++, p++)
      if ((*p & 0xC0) != 0x80) return false;
  }
  return true;
}

static const char* authName(WifiAuth a) {
  switch (a) {
    case AUTH_OPEN: return "open";
    case AUTH_WPA: return "wpa";
    case AUTH_WPA2: return "wpa2";
    case AUTH_WPA3: return "wpa3";
    case AUTH_WPA2_WPA3: return "wpa2-wpa3";
    case AUTH_ENTERPRISE: return "enterprise";
    default: return "other";
  }
}

// Keep one entry per SSID (the strongest); when the table is full the weakest entry makes room.
void WifiCtl::addScanResult(const ScanEntry& e) {
  if (e.ssid[0] == 0 || !validUtf8(e.ssid)) return;           // hidden, or a name that cannot be shown or typed
  for (int i = 0; i < nNets_; i++) {
    if (strcmp(nets_[i].ssid, e.ssid) == 0) {
      if (e.rssi > nets_[i].rssi) nets_[i] = e;
      return;
    }
  }
  if (nNets_ < WIFI_SCAN_MAX_NETS) { nets_[nNets_++] = e; return; }
  int weakest = 0;
  for (int i = 1; i < nNets_; i++)
    if (nets_[i].rssi < nets_[weakest].rssi) weakest = i;
  if (e.rssi > nets_[weakest].rssi) nets_[weakest] = e;
}

void WifiCtl::finishScan(int count) {
  scanning_ = false;
  scanDone_ = true;
  scanFailed_ = count < 0;
  nNets_ = 0;
  for (int i = 0; i < count; i++) {
    ScanEntry e;
    if (hal_.scanGet(i, &e)) addScanResult(e);
  }
  hal_.scanEnd();
  for (int i = 1; i < nNets_; i++) {                           // insertion sort, strongest first
    ScanEntry key = nets_[i];
    int j = i - 1;
    for (; j >= 0 && nets_[j].rssi < key.rssi; j--) nets_[j + 1] = nets_[j];
    nets_[j + 1] = key;
  }
}

bool WifiCtl::pollScanReply(char* out, size_t n) {
  if (!scanDone_) return false;
  scanDone_ = false;
  if (scanFailed_) { snprintf(out, n, "ERR scan-failed"); return true; }
  size_t pos = (size_t)snprintf(out, n, "WIFI SCAN [");
  bool first = true;
  for (int i = 0; i < nNets_; i++) {
    char esc[WIFI_SSID_MAX * 6 + 8], item[WIFI_SSID_MAX * 6 + 96];
    jsonEscape(nets_[i].ssid, esc, sizeof esc);
    int len = snprintf(item, sizeof item, "%s{\"ssid\":\"%s\",\"rssi\":%d,\"ch\":%d,\"auth\":\"%s\"}", first ? "" : ",",
                       esc, nets_[i].rssi, nets_[i].ch, authName(nets_[i].auth));
    if (len < 0 || pos + (size_t)len + 2 > n) break;         // keep room for "]" and the terminator
    memcpy(out + pos, item, (size_t)len);
    pos += (size_t)len;
    first = false;
  }
  out[pos++] = ']';
  out[pos] = 0;
  return true;
}

void WifiCtl::begin() {
  forceAp_ = hal_.loadForceAp();
  const char *hs, *hp;
  if (forceAp_) { toAp(); return; }
  if (hal_.loadCreds(ssid_, pass_)) { startJoin(NVS, 0); return; }
  if (hal_.headerCreds(&hs, &hp)) {
    snprintf(ssid_, sizeof ssid_, "%s", hs);
    snprintf(pass_, sizeof pass_, "%s", hp);
    startJoin(HEADER, 0);
    return;
  }
  toAp();
}

void WifiCtl::startJoin(Source src, uint32_t delayMs) {
  src_ = src;
  state_ = JOINING;
  mode_ = STA;
  attempt_ = 0;
  phase_ = KICK;
  phaseAt_ = hal_.millis() + delayMs;
  joinPending_ = true;
  pendingAp_ = false;
  lostAt_ = 0;
}

void WifiCtl::toAp() {
  hal_.apStart();
  mode_ = AP;
  joinPending_ = pendingAp_ = false;
  hal_.servicesStart();
}

void WifiCtl::stepJoin() {
  uint32_t now = hal_.millis();
  if (phase_ == KICK) {
    if ((int32_t)(now - phaseAt_) < 0) return;
    hal_.staDisconnect();
    phase_ = PAUSE;
    phaseAt_ = now + PAUSE_MS;
  } else if (phase_ == PAUSE) {
    if ((int32_t)(now - phaseAt_) < 0) return;
    hal_.staBegin(ssid_, pass_);
    phase_ = WAIT;
    phaseAt_ = now + ATTEMPT_MS;
  } else {
    if (hal_.staConnected()) {
      joinPending_ = false;
      state_ = IDLE;
      retried_ = false;
      if (src_ == SET) {
        hal_.saveCreds(ssid_, pass_);
        hal_.saveForceAp(false);
        forceAp_ = false;
      }
      hal_.servicesStart();
    } else if ((int32_t)(now - phaseAt_) >= 0) {
      if (++attempt_ < JOIN_ATTEMPTS) { phase_ = KICK; phaseAt_ = now; }
      else { toAp(); state_ = FAILED; }          // NVS untouched: a typo cannot brick auto-join
    }
  }
}

void WifiCtl::loop() {
  uint32_t now = hal_.millis();
  if (scanning_) {
    int r = hal_.scanPoll();
    if (r != -1) finishScan(r);
    else if ((int32_t)(now - scanAt_) >= (int32_t)SCAN_TIMEOUT_MS) finishScan(-2);
  }
  if (pendingAp_ && (int32_t)(now - phaseAt_) >= 0) {
    toAp();
    state_ = IDLE;
    return;
  }
  if (joinPending_) { stepJoin(); return; }
  if (mode_ == STA && state_ == IDLE) {            // link loss: one re-join, then the hotspot
    if (hal_.staConnected()) { lostAt_ = 0; return; }
    if (lostAt_ == 0) lostAt_ = now ? now : 1;
    if ((int32_t)(now - lostAt_) >= (int32_t)LINK_LOST_MS) {
      if (!retried_) { retried_ = true; startJoin(src_, 0); } else toAp();
    }
  }
}

void WifiCtl::status(char* out, size_t n) {
  char ip[20] = "", ss[200] = "";
  hal_.ip(ip, sizeof ip, mode_ == AP);
  jsonEscape(mode_ == STA ? ssid_ : "", ss, sizeof ss);
  char saved_s[WIFI_SSID_MAX + 1], saved_p[WIFI_PASS_MAX + 1];
  bool saved = hal_.loadCreds(saved_s, saved_p);
  bool up = mode_ == AP || hal_.staConnected();
  snprintf(out, n,
           "WIFI {\"mode\":\"%s\",\"state\":\"%s\",\"ssid\":\"%s\",\"ip\":\"%s\",\"rssi\":%d,\"saved\":%s,\"host\":\"%s\"}",
           mode_ == AP ? "ap" : "sta", state_ == JOINING ? "joining" : state_ == FAILED ? "failed" : "idle", ss,
           state_ == JOINING || !up ? "" : ip, mode_ == STA && up && state_ != JOINING ? hal_.rssi() : 0,
           saved ? "true" : "false", HOST_NAME);
}

// A management command means the user is here and wants something else: drop the join that the board started by
// itself (boot, or re-join after a link loss) and fall back to the hotspot. A user-started join is never cancelled.
void WifiCtl::cancelAutoJoin() {
  if (state_ != JOINING || src_ == SET) return;
  toAp();
  state_ = IDLE;
}

bool WifiCtl::handle(const char* line, char* out, size_t n) {
  while (*line == ' ' || *line == '\t') line++;
  if (!startsWith(line, "WIFI")) return false;
  if (strcmp(line, "WIFI?") == 0) { status(out, n); return true; }
  if (startsWith(line, "WIFI SET") || strcmp(line, "WIFI SCAN") == 0 || strcmp(line, "WIFI AP") == 0 ||
      strcmp(line, "WIFI CLEAR") == 0)
    cancelAutoJoin();
  if (startsWith(line, "WIFI SET")) {
    if (state_ == JOINING || scanning_ || scanDone_) { snprintf(out, n, "ERR busy"); return true; }
    char ssid[WIFI_SSID_MAX + 2], pass[WIFI_PASS_MAX + 2];
    if (!parseSet(line + 8, ssid, sizeof ssid, pass, sizeof pass)) { snprintf(out, n, "ERR bad-json"); return true; }
    size_t ls = strlen(ssid), lp = strlen(pass);
    if (ls == 0 || ls > WIFI_SSID_MAX) { snprintf(out, n, "ERR bad-ssid"); return true; }
    if (lp != 0 && (lp < 8 || lp > WIFI_PASS_MAX)) { snprintf(out, n, "ERR bad-pass"); return true; }
    memcpy(ssid_, ssid, ls + 1);
    memcpy(pass_, pass, lp + 1);
    startJoin(SET, REPLY_GRACE_MS);
    snprintf(out, n, "OK WIFI JOINING");
    return true;
  }
  if (strcmp(line, "WIFI SCAN") == 0) {
    if (state_ == JOINING || joinPending_ || pendingAp_ || scanning_ || scanDone_) { snprintf(out, n, "ERR busy"); return true; }
    if (!hal_.scanStart()) { snprintf(out, n, "ERR scan-failed"); return true; }
    scanning_ = true;
    scanAt_ = hal_.millis();
    out[0] = 0;                                            // deferred: pollScanReply() delivers the line
    return true;
  }
  if (strcmp(line, "WIFI AP") == 0) {
    if (scanning_ || scanDone_) { snprintf(out, n, "ERR busy"); return true; }
    forceAp_ = true;
    hal_.saveForceAp(true);
    pendingAp_ = true;
    joinPending_ = false;
    state_ = IDLE;
    phaseAt_ = hal_.millis() + REPLY_GRACE_MS;
    snprintf(out, n, "OK WIFI AP 192.168.4.1");
    return true;
  }
  if (strcmp(line, "WIFI CLEAR") == 0) {
    hal_.clearCreds();
    hal_.saveForceAp(false);
    forceAp_ = false;
    if (state_ == FAILED) state_ = IDLE;
    snprintf(out, n, "OK WIFI CLEARED");
    return true;
  }
  snprintf(out, n, "ERR bad-cmd");
  return true;
}

}  // namespace sed

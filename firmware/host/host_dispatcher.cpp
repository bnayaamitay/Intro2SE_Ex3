// Host build of the ESP32 dispatcher: same contract JSON-line protocol over stdin/stdout.
// Used by the test-suite (C++ <-> Python parity) and by `--transport subprocess`
// to run full simulations against the firmware logic without hardware.
#include <chrono>
#include <cstdio>
#include <cstring>
#include <string>
#include <iostream>

#include "../esp32_dispatcher/src/protocol.h"

static uint32_t micros_now() {
  using namespace std::chrono;
  return (uint32_t)duration_cast<microseconds>(steady_clock::now().time_since_epoch()).count();
}

int main() {
  std::ios::sync_with_stdio(false);
  static sed::ProtocolHandler handler;
  static char out[1536];   // same size as the firmware's reply buffer
  std::string line;
  while (std::getline(std::cin, line)) {
    if (!line.empty() && line.back() == '\r') line.pop_back();
    if (line.empty()) continue;
    if (line == "QUIT") break;
    if (handler.handle(line.c_str(), out, sizeof out, micros_now)) std::cout << out << '\n' << std::flush;
    handler.afterReply(micros_now);
  }
  return 0;
}

// Text line protocol between the PC simulator and the dispatcher (ESP32 or host).
// One request per line, one reply per line. See docs/06_protocol.md.
//
//   PING                              -> PONG <name> <version>
//   CFG <16 numbers>                  -> OK CFG
//   REQ <seq> <now> <pid> <onlyCar> <pax table> <cars>
//                                     -> ASSIGN <seq> <car> <pidx> <pmerge> <didx> <dmerge>
//                                               <score> <marginal> <board> <arrival> <evals> <micros>
//   STATS                             -> STATS <requests> <errors> <avg_micros> <max_micros>
//   anything malformed                -> ERR <seq|-> <reason>
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "planner.h"

namespace sed {

class ProtocolHandler {
 public:
  // Handle one input line (without newline); write the reply into `out` (no newline).
  // `micros_now` is a monotonic microsecond clock used only for latency statistics.
  void handle(const char* line, char* out, size_t out_size, uint32_t (*micros_now)());

  const Params& params() const { return params_; }
  uint32_t requests() const { return requests_; }

 private:
  bool parseRequest(const char* line, int* seq, int* newIdx, int* onlyCar, const char** err);
  Params params_;
  World world_;
  uint32_t requests_ = 0, errors_ = 0;
  uint64_t total_us_ = 0;
  uint32_t max_us_ = 0;
};

}  // namespace sed

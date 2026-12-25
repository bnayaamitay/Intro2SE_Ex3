// Line protocol between the PC simulator and the dispatcher (ESP32 or host build).
// Every contract message travels as ONE line of compact JSON exactly as defined in
// contract/CONTRACT.md (the message type is recognised by its keys, as the contract
// has no "type" field). See docs/06_protocol_and_esp32.md.
//
//   PING                                   -> PONG <name> <version>
//   SETTINGS {project settings JSON}       -> OK SETTINGS          (optional, before config)
//   {"seed":..,"building":{..}}            -> OK CONFIG            (contract SimulationConfig)
//   {"request_id","time_s","src","dst"}    -> {"request_id":..,"elevator_id":..}  (contract Response)
//   {"elevator_id","time_s","floor","queue",["persons"],["load_kg"]}
//                                          -> (no reply; contract ElevatorState)
//   EXPLAIN 1|0                            -> OK EXPLAIN           (record per-car scores; SETTINGS resets it)
//   SCORES                                 -> SCORES {"request_id":..,"mode":..,
//                                               "cars":[[id,score,marginal,board,arrival],..]}  (last Request;
//                                               null values: car not eligible or not considered) | ERR no scores
//   STATS                                  -> STATS requests=.. states=.. corrections=.. errors=..
//                                                   avg_us=.. max_us=..
//   anything malformed                     -> ERR <reason>   (for ElevatorState: counted only)
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "json.h"
#include "twin.h"

namespace sed {

class ProtocolHandler {
 public:
  // Handle one input line (without newline). Writes the reply into `out` (no newline)
  // and returns true, or returns false when the message has no reply (ElevatorState).
  // `micros_now` is a monotonic microsecond clock used only for latency statistics.
  bool handle(const char* line, char* out, size_t out_size, uint32_t (*micros_now)());

  const Twin& twin() const { return twin_; }
  uint32_t requests() const { return requests_; }

 private:
  bool configure(int root, const char** err);
  bool settings(int root, const char** err);
  bool parseFloors(int node, int* out, int* n, const char** err);
  int carIndex(const JNode& id) const;
  void writeScores(char* out, size_t out_size) const;

  Json json_;
  Twin twin_;
  Settings pending_;
  bool explain_ = false, have_scores_ = false;
  CarScore trace_[MAX_CARS];
  char scored_id_[64] = {0};     // request_id of the traced decision ("" if longer)
  uint32_t requests_ = 0, states_ = 0, errors_ = 0;
  uint64_t total_us_ = 0;
  uint32_t max_us_ = 0;
};

// Static RAM budget. The ESP32 DRAM segment holds ~125 KB of static data in total and the
// WiFi stack already uses most of it, so the handler (the only large object) is capped.
// Pointers are 8 bytes on the 64-bit host and 4 on the ESP32, so the host bound is looser.
static_assert(sizeof(ProtocolHandler) <= 60 * 1024, "ProtocolHandler outgrew the ESP32 static RAM budget");
static_assert(sizeof(World) <= 12 * 1024, "planner World outgrew its budget");

}  // namespace sed

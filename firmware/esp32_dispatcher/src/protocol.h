// Line protocol between the PC simulator and the dispatcher (ESP32 or host build).
// Every contract message travels as ONE line of compact JSON exactly as defined in
// contract/CONTRACT.md (the message type is recognised by its keys, as the contract
// has no "type" field). See docs/06_protocol_and_esp32.md.
//
// A state report (an object with "elevator_id" or "queue" and no "request_id") is NEVER answered,
// also when it is malformed, too long or arrives before the config: it is only counted in STATS
// errors, so later replies cannot shift by a line.  Every other line gets exactly one reply.
// An error reply to a message with a readable request_id ends with " request_id=<id>".
// A repeated request_id (one of the last MAX_REMEMBERED) gets the same elevator again and adds
// no passenger (its SCORES values are all null).
//
//   PING                                   -> PONG <name> <version>
//   SETTINGS {project settings JSON}       -> OK SETTINGS          (optional, before config)
//   {"seed":..,"building":{..}}            -> OK CONFIG            (contract SimulationConfig)
//   {"request_id","time_s","src","dst"}    -> {"request_id":..,"elevator_id":..}  (contract Response)
//   {"elevator_id","time_s","floor","queue",["persons"],["load_kg"]}
//                                          -> (never a reply; contract ElevatorState)
//   EXPLAIN 1|0                            -> OK EXPLAIN           (record per-car scores; SETTINGS resets it)
//   SCORES                                 -> SCORES {"request_id":..,"mode":..,
//                                               "cars":[[id,score,marginal,board,arrival],..]}  (last Request;
//                                               null values: car not eligible or not considered) | ERR no scores
//   STATS                                  -> STATS requests=.. states=.. corrections=.. errors=..
//                                                   avg_us=.. max_us=.. park_avg_us=.. park_max_us=..
//                                             avg/max: from reading a Request to its answer; park_*: moving the idle
//                                             cars after the answer was sent (averages are per Request)
//   anything else that is malformed        -> ERR <reason> [request_id=<id>]
#pragma once
#include <stddef.h>
#include <stdint.h>

#include "json.h"
#include "twin.h"

namespace sed {

constexpr int MAX_REMEMBERED = 256;   // answered request_ids kept (Python: MAX_REMEMBERED)

class ProtocolHandler {
 public:
  // Handle one input line (without newline). Writes the reply into `out` (no newline)
  // and returns true, or returns false when the message has no reply (a state report).
  // `micros_now` is a monotonic microsecond clock used only for latency statistics.
  bool handle(const char* line, char* out, size_t out_size, uint32_t (*micros_now)());

  // Call this after every line, when its reply is on the way and before the next line is read:
  // work that nobody waits for (deciding again where the idle cars wait).
  void afterReply(uint32_t (*micros_now)());

  // A line that did not fit in the input buffer; `head` is its beginning. Returns like `handle`.
  bool tooLong(const char* head, char* out, size_t out_size);

  // True if the raw text is (an attempt at) an ElevatorState, which is never answered.
  static bool looksLikeState(const char* line);

  const Twin& twin() const { return twin_; }
  uint32_t requests() const { return requests_; }

 private:
  bool configure(int root, const char** err);
  bool settings(int root, const char** err);
  bool parseFloors(int node, int* out, int* n, const char** err);
  int carIndex(const JNode& id) const;
  void writeScores(char* out, size_t out_size) const;
  bool request(int root, char* out, size_t out_size, uint32_t (*micros_now)());
  void elevatorState(int root);
  bool isState(int root) const;
  void refuse(int root, const char* reason, char* out, size_t out_size) const;
  int recall(uint64_t key) const;                 // car already given to this request, or -1
  void remember(uint64_t key, int car);

  // Total and longest duration of one kind of work.
  struct Timing {
    uint64_t total_us = 0;
    uint32_t max_us = 0;
    void add(uint32_t us) {
      total_us += us;
      if (us > max_us) max_us = us;
    }
    unsigned long average(uint32_t count) const { return count ? (unsigned long)(total_us / count) : 0; }
  };

  Json json_;
  Twin twin_;
  Settings pending_;
  bool explain_ = false, have_scores_ = false;
  CarScore trace_[MAX_CARS];
  char scored_id_[64] = {0};     // request_id of the traced decision ("" if longer)
  uint32_t requests_ = 0, states_ = 0, errors_ = 0;
  Timing answer_, park_;
  bool after_ = false;           // the last line was an answered Request
  uint64_t seen_key_[MAX_REMEMBERED];   // hashes of the answered request_ids, a ring
  uint8_t seen_car_[MAX_REMEMBERED];
  int nseen_ = 0, seen_next_ = 0;
};

// Static RAM budget. The ESP32 DRAM segment holds ~125 KB of static data in total and the
// WiFi stack already uses most of it, so the handler (the only large object) is capped.
// Pointers are 8 bytes on the 64-bit host and 4 on the ESP32, so the host bound is looser.
static_assert(sizeof(ProtocolHandler) <= 60 * 1024, "ProtocolHandler outgrew the ESP32 static RAM budget");
static_assert(sizeof(World) <= 8 * 1024, "planner World outgrew its budget");

}  // namespace sed

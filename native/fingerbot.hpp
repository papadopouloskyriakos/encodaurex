#pragma once
#include "archive.hpp"
namespace ea {
class SimulatedPress {
  std::string id = new_id();
  bool sent = false, acked = false, expired = false;
  unsigned duplicates = 0, ignored = 0;

public:
  std::string send() {
    require(!sent, "a press must not be retried");
    sent = true;
    return id;
  }
  void ack(const std::string &command, unsigned milliseconds) {
    if (!sent || command != id || expired || milliseconds >= 2000) {
      ++ignored;
      return;
    }
    if (acked)
      ++duplicates;
    else
      acked = true;
  }
  void expire() {
    if (!acked)
      expired = true;
  }
  Json status() const {
    return {{"command_id", id},
            {"transmissions", sent ? 1 : 0},
            {"status", acked     ? "acknowledged"
                       : expired ? "unknown"
                                 : "pending"},
            {"duplicate_acks", duplicates},
            {"ignored_acks", ignored},
            {"movement_verified", false},
            {"simulated", true}};
  }
};
inline Json fingerbot(const std::string &button, const std::string &scenario) {
  require(button == "record" || button == "stop" || button == "rewind" ||
              button == "play",
          "unknown transport button");
  SimulatedPress press;
  auto id = press.send();
  unsigned delay = 0;
  if (scenario == "delayed" || scenario == "duplicate") {
    delay = 1500;
    press.ack(id, delay);
    if (scenario == "duplicate")
      press.ack(id, 1550);
  } else if (scenario == "late") {
    delay = 2500;
    press.expire();
    press.ack(id, delay);
  } else
    require(scenario == "lost", "expected delayed, duplicate, late or lost");
  press.expire();
  auto receipt = press.status();
  receipt["button"] = button;
  receipt["ack_delay_ms"] = delay ? Json(delay) : Json(nullptr);
  return receipt;
}
} // namespace ea

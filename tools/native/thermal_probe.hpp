#pragma once
#include "system.hpp"
#include <nlohmann/json.hpp>

namespace ea::probe {
using Json = nlohmann::json;
using safety::Path;
struct LinuxTree {
  Path sys, proc;
  Json inventory() const;
  Json counters() const;
  Json sample() const;
};
Json delta(const Json &first, const Json &last, double elapsed, long ticks);
Json summarize(Json first, Json last, Json samples, double elapsed, long ticks);
Json window(const LinuxTree &, int seconds);
} // namespace ea::probe

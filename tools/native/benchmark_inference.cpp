#include "benchmark.hpp"
#include "cpu_session.hpp"
#include "system.hpp"
#include <sched.h>
namespace ea::benchmark {
namespace {
int a76() {
  cpu_set_t allowed;
  require(!sched_getaffinity(0, sizeof(allowed), &allowed),
          "CPU affinity unavailable");
  std::istringstream input(safety::contents("/proc/cpuinfo"));
  std::string line;
  int cpu = -1, implementer = -1, part = -1, selected = CPU_SETSIZE;
  auto finish = [&] {
    if (cpu >= 0 && cpu < CPU_SETSIZE && CPU_ISSET(cpu, &allowed) &&
        implementer == 0x41 && part == 0xd0b)
      selected = std::min(selected, cpu);
    cpu = implementer = part = -1;
  };
  while (std::getline(input, line)) {
    if (line.empty()) {
      finish();
      continue;
    }
    auto pos = line.find(':');
    if (pos == std::string::npos)
      continue;
    auto key = line.substr(0, pos);
    key.erase(key.find_last_not_of(" \t") + 1);
    if (key == "processor")
      cpu = std::stoi(line.substr(pos + 1));
    if (key == "CPU implementer")
      implementer = std::stoi(line.substr(pos + 1), nullptr, 0);
    if (key == "CPU part")
      part = std::stoi(line.substr(pos + 1), nullptr, 0);
  }
  finish();
  require(selected < CPU_SETSIZE, "no identified allowed Cortex-A76");
  return selected;
}
struct Inference final : Engine {
  int cpu;
  CpuSession session;
  Inference(const Options &opts)
      : cpu(opts.a76 ? a76() : -1), session(opts.model, opts.threads) {
    settings = {{"runtime", session.runtime.version()},
                {"threads", opts.threads},
                {"spinning", false},
                {"provider", "CPUExecutionProvider"},
                {"graph_sha256", session.graph_hash},
                {"selected_cpu", cpu < 0 ? Json(nullptr) : Json(cpu)}};
  }
  std::vector<float> decode(const Bytes &data, const Part &part,
                            size_t books) override {
    cpu_set_t original, selected;
    if (cpu >= 0) {
      require(!sched_getaffinity(0, sizeof(original), &original) &&
                  CPU_ISSET(cpu, &original),
              "selected CPU no longer allowed");
      CPU_ZERO(&selected);
      CPU_SET(cpu, &selected);
      require(!sched_setaffinity(0, sizeof(selected), &selected),
              "cannot pin decoder");
    }
    try {
      observed_before = sched_getcpu();
      auto audio = session.segment(data, part, books);
      observed_after = sched_getcpu();
      auto samples = audio.GetTensorData<float>();
      std::vector<float> result(samples, samples + 640 * part.tokens);
      if (cpu >= 0)
        require(!sched_setaffinity(0, sizeof(original), &original),
                "cannot restore decoder affinity");
      return result;
    } catch (...) {
      if (cpu >= 0)
        sched_setaffinity(0, sizeof(original), &original);
      throw;
    }
  }
};
} // namespace
std::unique_ptr<Engine> inference_engine(const Options &opts) {
  return std::make_unique<Inference>(opts);
}
} // namespace ea::benchmark

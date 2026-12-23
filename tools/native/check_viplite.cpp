#include "system.hpp"
#include "vip_network.hpp"
#include <map>
#include <set>
#include <sys/resource.h>

namespace {
using namespace ea;
using namespace ea::safety;
namespace fs = std::filesystem;
std::string sha(const Bytes &bytes) {
  std::string result;
  for (auto byte : digest(bytes)) {
    result += "0123456789abcdef"[byte >> 4];
    result += "0123456789abcdef"[byte & 15];
  }
  return result;
}
long long interrupts() {
  for (auto &line : lines(contents("/proc/interrupts", 4 * 1024 * 1024))) {
    std::istringstream row(line);
    std::vector<std::string> words{std::istream_iterator<std::string>(row), {}};
    if (words.size() < 3 || words.back() != "vipcore_0")
      continue;
    long long total = 0;
    size_t index = 1;
    for (; index < words.size() &&
           words[index].find_first_not_of("0123456789") == std::string::npos;
         ++index)
      total += std::stoll(words[index]);
    check(index > 1, "missing NPU interrupt count");
    return total;
  }
  throw Error("NPU interrupt unavailable");
}
void await_guard() {
  auto ready_var = getenv("EA_READY_FILE"), go_var = getenv("EA_GO_FILE");
  check(geteuid() != 0 && ready_var && go_var,
        "requires the unprivileged Cubie worker under encodaurex-npu-guard");
  Path ready = ready_var, go = go_var;
  check(ready.filename() == "ready" && go.filename() == "go" &&
            ready.parent_path() == go.parent_path(),
        "invalid guard paths");
  owned_directory(ready.parent_path());
  check(optional_text("/proc/device-tree/model") == "Radxa Cubie A7Z" &&
            !fs::exists(go),
        "expected Cubie and fresh guard");
  Output flag(ready);
  flag.write("ready\n", 6);
  flag.commit();
  auto deadline = Clock::now() + 180s;
  while (!fs::exists(go)) {
    running();
    check(Clock::now() < deadline, "guard release timeout");
    std::this_thread::sleep_for(50ms);
  }
  check(trim(contents(go, 32)) == "go", "invalid guard release");
}
Json run(int argc, char **argv) {
  std::map<std::string, std::string> options;
  std::set<std::string> allowed{"--library", "--nbg",          "--sha256",
                                "--input",   "--input-sha256", "--output",
                                "--stage",   "--control",      "--dfp13"};
  for (int index = 1; index < argc; ++index) {
    std::string key = argv[index];
    check(allowed.contains(key) && !options.contains(key),
          "unknown or repeated VIPLite option");
    if (key == "--control" || key == "--dfp13")
      options[key] = "yes";
    else {
      check(++index < argc, "missing option value");
      options[key] = argv[index];
    }
  }
  bool control = options.contains("--control"),
       dfp = options.contains("--dfp13");
  auto stage = options.contains("--stage") ? options.at("--stage") : "full";
  check(stage == "full" || stage == "stage2" || stage == "stage3",
        "unsupported NPU stage");
  check((!control || (!dfp && stage == "full" && !options.contains("--input") &&
                      !options.contains("--input-sha256"))) &&
            (!dfp || stage == "full"),
        "invalid control, stage or DFP13 selection");
  Path output = options.at("--output"),
       library = fs::absolute(options.at("--library"));
  check(fs::symlink_status(output).type() == fs::file_type::not_found,
        "output already exists");
  auto hash = options.at("--sha256");
  auto binary = vip::checked(options.at("--nbg"), hash, 100000000);
  vip::check_header(binary);
  Bytes input, expected, result;
  vip::PortContract contract;
  contract.dfp13 = dfp;
  if (control) {
    std::array<float, 4> values{-2, 0, 1, 3};
    input.resize(sizeof(values));
    memcpy(input.data(), values.data(), input.size());
    values[0] = 0;
    expected.resize(input.size());
    memcpy(expected.data(), values.data(), input.size());
    contract.format = VIP_BUFFER_FORMAT_FP32;
    contract.input = contract.output = {4, 1, 1, 1};
  } else {
    if (stage == "stage2")
      contract.output = {6000, 1, 128, 1};
    if (stage == "stage3")
      contract.output = {24000, 1, 64, 1};
    input = vip::checked(options.at("--input"), options.at("--input-sha256"),
                         153600);
    check(input.size() == 153600, "invalid feature length");
  }
  await_guard();
  auto before = interrupts();
  auto cpu = std::clock();
  auto begin = Clock::now();
  Fd saved(dup(STDOUT_FILENO));
  check(saved.value >= 0 && !fflush(nullptr) &&
            dup2(STDERR_FILENO, STDOUT_FILENO) >= 0,
        "cannot isolate SDK messages");
  vip::Network network;
  network.open(library, std::move(binary), contract);
  auto setup = std::chrono::duration<double>(Clock::now() - begin).count();
  auto report = network.run_raw(input, result);
  check(network.close(), "VIPLite cleanup failed");
  check(!fflush(nullptr) && dup2(saved.value, STDOUT_FILENO) >= 0,
        "cannot restore report channel");
  auto end = Clock::now();
  auto after = interrupts();
  check(after > before, "no hardware interrupt increment");
  check(!control || result == expected, "control output mismatch");
  rusage usage{};
  check(!getrusage(RUSAGE_SELF, &usage), "cannot measure RSS");
  report.update(
      Json{{"api_version", "0x20003"},
           {"target", "0x1000003b"},
           {"nbg_sha256", hash},
           {"input_shape_whcn", contract.input},
           {"output_shape_whcn", contract.output},
           {"format", int(contract.format)},
           {"output_dfp", dfp ? Json(13) : Json(nullptr)},
           {"setup_seconds", setup},
           {"cpu_fallback", false},
           {"irq_before", before},
           {"irq_after", after},
           {"wall_seconds", std::chrono::duration<double>(end - begin).count()},
           {"start_monotonic",
            std::chrono::duration<double>(begin.time_since_epoch()).count()},
           {"end_monotonic",
            std::chrono::duration<double>(end.time_since_epoch()).count()},
           {"cpu_seconds", double(std::clock() - cpu) / CLOCKS_PER_SEC},
           {"peak_rss_kib", usage.ru_maxrss},
           {"input_sha256", sha(input)},
           {"output_sha256", sha(result)},
           {"output_bytes", result.size()}});
  running();
  Output file(output);
  file.write(result.data(), result.size());
  file.commit();
  return report;
}
} // namespace
int main(int argc, char **argv) {
  try {
    ea::safety::watch_signals();
    std::cout << run(argc, argv).dump() << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}

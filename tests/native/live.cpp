#include "bench.hpp"
#include "system.hpp"
namespace {
using namespace ea::safety;
void run(const Path &root, const Path &binary, const Path &fixture,
         const Path &model, std::string scenario) {
  auto wav = root / "carrier.wav", pcm = root / "live.pcm",
       log = root / "receipt";
  {
    ea::Output out(wav);
    ea::Writer writer(out);
    ea::encode(writer, ea::load(fixture, ea::limit), 2);
    writer.finish();
  }
  std::string bytes = contents(wav, 8 << 20);
  if (scenario == "repair") {
    ea::Wave wave(wav);
    auto packets = ea::scan(wave.signal).at("packets");
    auto start =
        size_t((packets.at(3).at("start").get<double>() + .15) * ea::rate);
    bytes.replace(44 + 4 * start, 12000, 12000, '\0');
  }
  Fd input, feeder;
  pair(input, feeder);
  Fd audio(open(pcm.c_str(), O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600)),
      errors(open(log.c_str(), O_CREAT | O_EXCL | O_WRONLY | O_CLOEXEC, 0600));
  Child worker({binary, "player", "live", "--model", model}, audio.value,
               input.value, errors.value);
  input.reset();
  size_t withheld = 4 * ea::rate / 2;
  emit(feeder.value, bytes.substr(0, bytes.size() - withheld));
  auto until = Clock::now() + 5s;
  while (!std::filesystem::file_size(pcm)) {
    check(Clock::now() < until, "decoder waited for EOF");
    std::this_thread::sleep_for(20ms);
  }
  check(worker.poll() < 0, "receiver exited before EOF");
  if (scenario != "cut")
    emit(feeder.value, bytes.substr(bytes.size() - withheld));
  feeder.reset();
  int status = -1;
  while (status < 0) {
    check(Clock::now() < until + 5s, "live worker timeout");
    status = worker.poll();
    std::this_thread::sleep_for(20ms);
  }
  auto report = ea::Json::parse(contents(log));
  check(report.at("first_sound_seconds").is_number() &&
            report.at("first_pcm_seconds").is_number() &&
            report.at("gaps").is_array(),
        "missing live timing");
  if (scenario == "cut") {
    check(status != 0 && !report["final_integrity"], "cut-off passed");
    return;
  }
  check(status == 0 && report["final_integrity"] &&
            report["live_repairs"].size() == size_t(scenario == "repair"),
        "invalid live verdict");
  auto reference = root / "reference.wav";
  Child offline(
      {binary, "cpu", "decode", fixture, reference, "--model", model});
  offline.finish(Clock::now() + 15s);
  ea::Wave expected(reference);
  auto actual = ea::load(pcm, ea::limit);
  check(std::ranges::equal(actual, expected.pcm()),
        "online PCM differs from offline");
}
} // namespace
int main(int argc, char **argv) {
  char path[] = "/tmp/ea-live-XXXXXX";
  try {
    ea::require(argc == 5 && mkdtemp(path),
                "expected binary, fixture, model, scenario");
    signal(SIGPIPE, SIG_IGN);
    run(path, argv[1], argv[2], argv[3], argv[4]);
    std::filesystem::remove_all(path);
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    std::filesystem::remove_all(path);
    return 1;
  }
}

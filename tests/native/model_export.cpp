#include "profile_config.hpp"
using namespace ea::safety;
namespace fs = std::filesystem;
namespace {
int test(const Path &program, const Path &checkpoint, const Path &library,
         const std::string &mode, const Path &partition) {
  char pattern[] = "/tmp/ea-export-test-XXXXXX";
  check(mkdtemp(pattern), "cannot stage test");
  struct Temp {
    Path path;
    ~Temp() {
      std::error_code error;
      fs::remove_all(path, error);
    }
  } root{pattern};
  auto result = root.path / "bundle",
       bad = root.path / "encodec_48khz-7e698e3e.th";
  store(bad, "not a checkpoint");
  auto invoke = [&](const std::vector<std::string> &args, bool expect_success) {
    Child child(args);
    int status;
    auto deadline = Clock::now() + 90s;
    while ((status = child.poll()) < 0) {
      check(Clock::now() < deadline, "model tool timed out");
      std::this_thread::sleep_for(20ms);
    }
    check(status == (expect_success ? 0 : 1), "unexpected model tool status");
  };
  auto call = [&](const Path &source, bool ok) {
    invoke({program, mode, source, result, library}, ok);
  };
  call(bad, false);
  check(!fs::exists(result), "rejected input published a model");
  fs::create_directory(result);
  store(result / "keep", "prior model");
  call(checkpoint, false);
  check(contents(result / "keep") == "prior model", "existing model changed");
  fs::remove_all(result);
  call(checkpoint, true);
  auto manifest = Json::parse(contents(result / "manifest.json", 16384));
  auto match = [&](const std::string &name, const Json &bytes,
                   const Json &hash) {
    check(fs::file_size(result / name) == bytes.get<size_t>() &&
              file_hash(result / name) == hash,
          "exported graph does not match receipt");
  };
  if (mode.starts_with("split-")) {
    check(manifest.at("parity").size() == 2, "missing split comparisons");
    for (auto name : {"front.onnx", "back.onnx"}) {
      const auto &entry = manifest.at("files").at(name);
      match(name, entry.at("bytes"), entry.at("sha256"));
    }
  } else {
    bool encoder = mode == "encoder";
    check(manifest.at("parity").size() == (encoder ? 9 : 12),
          "missing dynamic comparisons");
    match(encoder ? "encoder.onnx" : "decoder.onnx", manifest.at("graph_bytes"),
          manifest.at("graph_sha256"));
  }
  if (mode == "split-hybrid-conv") {
    for (auto stage : {"stage2", "stage3"}) {
      auto folder = root.path / stage;
      invoke({partition, result, stage, folder}, true);
      auto meta = Json::parse(contents(folder / "manifest.json"));
      for (auto name : {"prefix.onnx", "remainder.onnx"})
        check(file_hash(folder / name) ==
                  meta.at("files").at(name).at("sha256"),
              "partition digest differs");
    }
    auto probe = root.path / "probe";
    invoke({partition, "lower", result / "back.onnx", probe, "--native-elu",
            "--native-norm", "--prefix", "/10/Add_output_0"},
           true);
    auto metadata = Json::parse(contents(probe / "lowering.json"));
    check(metadata.at("native_group_normalizations") == 12 &&
              metadata.at("output_bytes") == 3072000,
          "wrong stage 3 lowering");
    auto rejected = root.path / "rejected";
    invoke({partition, "lower", result / "back.onnx", rejected, "--prefix",
            "unknown"},
           false);
    invoke({partition, result, "full", rejected, "--dfp13", "--nbg", bad},
           false);
    check(!fs::exists(rejected), "published invalid probe or NBG");
    store(result / "manifest.json", "{\"contract\":1,\"contract\":2}");
    invoke({partition, result, "stage2", rejected}, false);
    check(!fs::exists(rejected), "published partition with invalid provenance");
  }
  for (const auto &entry : fs::directory_iterator(root.path))
    check(!entry.path().filename().string().starts_with(".ea-export-"),
          "abandoned staging directory");
  return 0;
}
} // namespace
int main(int argc, char **argv) {
  try {
    check(argc == 6,
          "expected exporter checkpoint runtime mode and partitioner");
    return test(argv[1], argv[2], argv[3], argv[4], argv[5]);
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}

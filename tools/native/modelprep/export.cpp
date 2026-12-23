#include "model.hpp"
#include <fcntl.h>
#include <iostream>
#include <sys/stat.h>
#include <unistd.h>

namespace ea::model {
std::string contract(bool encoder) {
  return encoder ? "encodaurex-48khz-encoder-fp32-v1"
                 : "encodaurex-48khz-fp32-v1";
}
void save(const Path &path, const std::string &value) {
  Output file(path);
  file.write(value.data(), value.size());
  file.commit();
}
Json run(const std::string &mode, const Path &weights, const Path &output,
         const Path &runtime) {
  bool encoder = mode == "encoder", phase = mode.ends_with("-conv"),
       split = mode.starts_with("split-");
  std::string normalization;
  if (split) {
    normalization = mode.substr(6);
    if (phase)
      normalization.resize(normalization.size() - 5);
  }
  require(
      encoder || mode == "decoder-conv" || mode == "decoder" ||
          (split && (normalization == "hybrid" || normalization == "instance" ||
                     normalization == "reduce")),
      "unknown export mode");
  require(runtime.is_absolute() && std::filesystem::is_regular_file(runtime),
          "supply an absolute ONNX Runtime library path");
  require(std::filesystem::symlink_status(output).type() ==
              std::filesystem::file_type::not_found,
          "model output already exists");
  auto storages = read_weights(weights);
  auto pattern = (output.parent_path() / ".ea-export-XXXXXX").string();
  require(mkdtemp(pattern.data()), "cannot stage model beside output");
  struct Staging {
    Path path;
    ~Staging() {
      std::error_code error;
      std::filesystem::remove_all(path, error);
    }
  } temp{pattern};
  Json manifest = {{"checkpoint_sha256", checkpoint},
                   {"reference", "native ATen eager CPU"}};
  if (split) {
    auto graphs = split_graphs(storages, normalization, phase);
    manifest.update(Json{
        {"contract", "encodaurex-static-split-v1"},
        {"normalization", normalization},
        {"transpose", phase ? "conv" : "native"},
        {"tokens", 150},
        {"execution", "CPU proxy only, no vendor compilation or acceleration"},
        {"input_shape", {1, 512, 1, 150}},
        {"output_shape", {1, 2, 1, 48000}},
        {"transfer_fp32_bytes", {{"input", 307200}, {"output", 384000}}},
        {"parity", verify_split(storages, graphs, runtime)}});
    for (auto name : {"front.onnx", "back.onnx"}) {
      const auto &data =
          std::string_view(name) == "front.onnx" ? graphs.first : graphs.second;
      save(temp.path / name, data);
      manifest["files"][name] = {
          {"bytes", data.size()},
          {"sha256", sha(Bytes(data.begin(), data.end()))}};
    }
  } else {
    auto model = graph(storages, encoder, phase);
    auto checks = verify(storages, model, encoder, runtime, temp.path);
    manifest.update(
        Json{{"contract", contract(encoder)},
             {"graph_bytes", model.size()},
             {"graph_sha256", sha(Bytes(model.begin(), model.end()))},
             {"parity", checks}});
    if (!encoder)
      manifest.update(Json{{"sample_rate", 48000},
                           {"channels", 2},
                           {"codebooks", {2, 4}},
                           {"tokens", {1, 150}},
                           {"dtype", "float32"},
                           {"transpose", phase ? "conv" : "native"}});
    else {
      manifest["music_regression_verified"] = true;
      for (const auto &item : checks)
        manifest["parity_samples"].push_back(item.at("samples"));
    }
    save(temp.path / (encoder ? "encoder.onnx" : "decoder.onnx"), model);
  }
  save(temp.path / "manifest.json", manifest.dump(2) + "\n");
  require(renameat2(AT_FDCWD, temp.path.c_str(), AT_FDCWD, output.c_str(),
                    RENAME_NOREPLACE) == 0,
          "cannot publish model without overwrite");
  return manifest;
}
} // namespace ea::model
int main(int argc, char **argv) {
  try {
    ea::require(argc == 5,
                "usage: encodaurex-export "
                "encoder|decoder[-conv]|split-{hybrid,instance,reduce}[-conv] "
                "CHECKPOINT NEW_DIRECTORY ORT_LIBRARY");
    std::cout << ea::model::run(argv[1], argv[2], argv[3], argv[4]).dump()
              << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}

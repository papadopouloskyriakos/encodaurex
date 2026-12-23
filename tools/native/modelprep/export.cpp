#include "model.hpp"
#include <archive.h>
#include <archive_entry.h>
#include <charconv>
#include <fcntl.h>
#include <iostream>
#include <sys/stat.h>
#include <unistd.h>

namespace ea::model {
std::string contract(bool encoder) {
  return encoder ? "encodaurex-48khz-encoder-fp32-v1"
                 : "encodaurex-48khz-fp32-v1";
}
std::string sha(const Bytes &bytes) {
  std::string result;
  for (auto byte : digest(bytes)) {
    result += "0123456789abcdef"[byte >> 4];
    result += "0123456789abcdef"[byte & 15];
  }
  return result;
}
Weights read_weights(const Path &path) {
  require(path.filename() == "encodec_48khz-7e698e3e.th",
          "expected official 48 kHz checkpoint name");
  auto bytes = load(path, 80'000'000);
  require(sha(bytes) == checkpoint, "checkpoint digest mismatch");
  std::unique_ptr<archive, decltype(&archive_read_free)> reader(
      archive_read_new(), archive_read_free);
  require(reader &&
              archive_read_support_format_zip(reader.get()) == ARCHIVE_OK &&
              archive_read_open_memory(reader.get(), bytes.data(),
                                       bytes.size()) == ARCHIVE_OK,
          "cannot read checkpoint");
  archive_entry *entry;
  Weights result;
  int status;
  while ((status = archive_read_next_header(reader.get(), &entry)) ==
         ARCHIVE_OK) {
    std::string_view name = archive_entry_pathname(entry);
    if (!name.starts_with("archive/data/"))
      continue;
    name.remove_prefix(sizeof("archive/data/") - 1);
    int index = -1;
    auto parsed =
        std::from_chars(name.data(), name.data() + name.size(), index);
    auto size = archive_entry_size(entry);
    require(parsed.ec == std::errc{} && parsed.ptr == name.end() &&
                index >= 0 && index < 224 && size > 0 && size <= 10'000'000 &&
                !result.contains(index),
            "invalid tensor storage");
    auto &storage = result[index];
    storage.resize(size);
    require(archive_read_data(reader.get(), storage.data(), size) == size,
            "truncated tensor storage");
  }
  require(status == ARCHIVE_EOF && result.size() == 224,
          "incomplete checkpoint");
  return result;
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

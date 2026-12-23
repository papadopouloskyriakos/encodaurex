#include "model.hpp"
#include <archive.h>
#include <archive_entry.h>
#include <charconv>

namespace ea::model {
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
} // namespace ea::model

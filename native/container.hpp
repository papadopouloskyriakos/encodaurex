#pragma once
#include "bench.hpp"
#include <set>

namespace ea {
inline uint64_t word(const Bytes &data, size_t start, size_t count) {
  require(start <= data.size() && count <= data.size() - start,
          "truncated music container");
  uint64_t result = 0;
  for (size_t idx = 0; idx < count; idx++)
    result = (result << 8) | data[start + idx];
  return result;
}
struct Part {
  size_t begin, end, offset, count, tokens;
  float scale;
};
struct Music {
  size_t samples, books;
  Json meta;
  std::vector<Part> frames;
};
inline Music inspect(const Bytes &data, bool partial = false) {
  require(data.size() >= 9 && !memcmp(data.data(), "ECDC\0", 5),
          "unsupported ECDC signature");
  size_t size = word(data, 5, 4);
  require(size && size <= 4096 && size <= data.size() - 9,
          "invalid ECDC header size");
  std::set<std::string> keys;
  auto meta =
      Json::parse(data.begin() + 9, data.begin() + 9 + size,
                  [&](int, Json::parse_event_t event, Json &value) {
                    if (event == Json::parse_event_t::key)
                      require(keys.insert(value.get<std::string>()).second,
                              "duplicate ECDC field");
                    return true;
                  });
  require(meta.is_object() && meta.size() == 4 &&
              meta.at("m") == "encodec_48khz" && meta.at("lm") == false &&
              meta.at("al").is_number_unsigned() &&
              meta.at("nc").is_number_unsigned(),
          "invalid stereo ECDC metadata");
  auto samples = meta["al"].get<uint64_t>(), books = meta["nc"].get<uint64_t>();
  require(samples >= 1 && samples <= uint64_t(rate) * 3600 * 6 &&
              (books == 2 || books == 4),
          "ECDC dimensions out of bounds");
  Music music{samples, books, meta, {}};
  size_t cursor = 9 + size;
  for (size_t offset = 0; offset < samples; offset += 47520) {
    size_t count = std::min<size_t>(48000, samples - offset),
           tokens = (count + 319) / 320, bits = tokens * books * 10,
           end = cursor + 4 + (bits + 7) / 8;
    if (partial && end > data.size())
      return music;
    require(end <= data.size(), "truncated ECDC segment");
    auto scale = std::bit_cast<float>(uint32_t(word(data, cursor, 4)));
    require(std::isfinite(scale) && scale >= 0 &&
                (bits % 8 == 0 || (data[end - 1] >> (bits % 8)) == 0),
            "invalid scale or bit padding");
    music.frames.push_back({cursor, end, offset, count, tokens, scale});
    cursor = end;
  }
  require(cursor == data.size(), "unexpected trailing ECDC data");
  return music;
}
inline std::vector<int64_t> unpack_codes(const Bytes &data, const Part &part,
                                         size_t books) {
  std::vector<int64_t> codes(4 * part.tokens);
  size_t bit = 0;
  for (size_t token = 0; token < part.tokens; token++)
    for (size_t book = 0; book < books; book++) {
      unsigned code = 0;
      for (unsigned idx = 0; idx < 10; idx++, bit++)
        code |= ((data[part.begin + 4 + bit / 8] >> (bit % 8)) & 1) << idx;
      codes[book * part.tokens + token] = code;
    }

  return codes;
}
inline std::string digest_hex(const Bytes &data) {
  std::string hash;
  for (auto byte : digest(data)) {
    hash += "0123456789abcdef"[byte >> 4];
    hash += "0123456789abcdef"[byte & 15];
  }
  return hash;
}
} // namespace ea

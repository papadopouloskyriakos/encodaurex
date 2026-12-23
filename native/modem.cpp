#include "bench.hpp"
#include <map>
#include <optional>
#include <tuple>
#include <zlib.h>

namespace ea {
namespace {
const Bytes sync1{0xd3, 0x91, 0xc5, 0xa7, 0x6e, 0x28, 0xb0, 0x4f};
const Bytes sync2{0xe2, 0x5c, 0xa7, 0x19, 0xf0, 0x34, 0x8b, 0xd6};
constexpr int step[]{0, 1, 3, 2};
using Halves = std::array<Bytes, 2>;
using Slot = std::tuple<int, unsigned, int>;
void put(Bytes &out, uint64_t number, int width) {
  while (width--)
    out.push_back(number >> (width * 8));
}
uint64_t get(const Bytes &bytes, size_t at, int width) {
  uint64_t result = 0;
  while (width--)
    result = (result << 8) | bytes.at(at++);
  return result;
}
void append(Bytes &out, const Bytes &value) {
  out.insert(out.end(), value.begin(), value.end());
}
uint32_t crc(const Bytes &bytes) {
  return crc32(0, bytes.data(), bytes.size());
}
void checksum(Bytes &value) { put(value, crc(value), 4); }
Bytes slice(const Bytes &value, size_t begin, size_t end) {
  return Bytes(value.begin() + begin, value.begin() + end);
}
Halves split(const Bytes &body) {
  Halves halves;
  for (size_t idx = 0; idx < body.size(); idx++)
    halves[idx % 2].push_back(body[idx]);
  if (body.size() % 2)
    halves[1].push_back(0);
  return halves;
}
Bytes join(const Halves &parts, size_t size) {
  require(!(size % 2) || parts[1].back() == 0, "nonzero channel padding");
  Bytes result(size);
  for (size_t idx = 0; idx < size; idx++)
    result[idx] = parts[idx % 2][idx / 2];
  return result;
}
std::vector<Slot> schedule(size_t total, bool fec) {
  std::vector<Slot> result{{0, 0, 0}, {0, 0, 0}};
  unsigned blocks = (total + 1023) / 1024, groups = (blocks + 3) / 4;
  for (unsigned pair = 0; pair < groups; pair += 2)
    for (int slot = 0; slot < 4 + int(fec); slot++)
      for (unsigned group = pair; group < std::min(pair + 2, groups); group++)
        if (slot == 4 || group * 4 + slot < blocks)
          result.emplace_back(slot == 4 ? 2 : 1, group, slot);
  result.emplace_back(3, 0, 0);
  return result;
}
Bytes sealed(const Bytes &data, unsigned index) {
  size_t start = index * 1024,
         count = std::min<size_t>(1024, data.size() - start);
  Bytes block = slice(data, start, start + count), tag;
  put(tag, index, 4);
  put(tag, count, 2);
  append(tag, block);
  block.resize(1024);
  put(block, crc(tag), 4);
  return block;
}
void xor_into(Bytes &target, const Bytes &other) {
  for (size_t idx = 0; idx < target.size(); idx++)
    target[idx] ^= other[idx];
}
struct Basis {
  std::array<double, 20> cosine{}, sine{};
  std::array<std::array<int16_t, 40>, 16> waves{};
  Basis() {
    for (int idx = 0; idx < 20; idx++) {
      double angle = 2 * pi * 4800 * idx / rate;
      cosine[idx] = cos(angle);
      sine[idx] = sin(angle);
      for (int left = 0; left < 4; left++)
        for (int right = 0; right < 4; right++) {
          auto &symbol = waves[left * 4 + right];
          symbol[idx * 2] = lround(8192 * cos(angle + left * pi / 2));
          symbol[idx * 2 + 1] = lround(8192 * cos(angle + right * pi / 2));
        }
    }
  }
};
const Basis basis;
void transmit(Writer &writer, const Halves &bytes, bool training) {
  if (training) {
    writer.silence(576);
    for (int idx = 0; idx < 64; idx++)
      writer.pcm(basis.waves[0].data(), 20);
  }
  writer.pcm(basis.waves[0].data(), 20);
  int left = 0, right = 0;
  for (size_t idx = 0; idx < bytes[0].size(); idx++)
    for (int shift = 6; shift >= 0; shift -= 2) {
      left = (left + step[(bytes[0][idx] >> shift) & 3]) % 4;
      right = (right + step[(bytes[1][idx] >> shift) & 3]) % 4;
      writer.pcm(basis.waves[left * 4 + right].data(), 20);
    }
}
bool carrier(const Signal &signal, size_t start) {
  if (start + 20 > signal.frames)
    return false;
  for (int half : {0, 10}) {
    std::array<std::complex<double>, 2> values{};
    for (int offset = half; offset < half + 10; offset++) {
      auto samples = signal.sample(start + offset);
      auto axis = std::complex(basis.cosine[offset], -basis.sine[offset]);
      for (int side = 0; side < 2; side++)
        values[side] += samples[side] * axis;
    }
    if (std::min(abs(values[0]), abs(values[1])) < 5120)
      return false;
  }
  return true;
}
struct Clock {
  const Signal &signal;
  double pos, period = 20;
  bool adaptive;
  std::array<int, 2> symbol() {
    std::array<std::complex<double>, 2> value{};
    for (int idx = adaptive ? 5 : 0; idx < (adaptive ? 15 : 20); idx++) {
      auto pair = signal.at(pos + idx * period / 20);
      auto axis = std::complex(basis.cosine[idx], -basis.sine[idx]);
      for (int side = 0; side < 2; side++)
        value[side] += pair[side] * axis;
    }
    double ar = 0, ai = 0;
    std::array<int, 2> phases;
    for (int side = 0; side < 2; side++) {
      require(abs(value[side]) >= (adaptive ? 320 : 640), "weak carrier");
      auto angle = arg(value[side]);
      phases[side] = (int(lrint(angle / (pi / 2))) + 4) % 4;
      ar += cos(4 * angle);
      ai += sin(4 * angle);
    }
    if (adaptive) {
      double error = atan2(ai, ar) * period / (16 * pi);
      period -= .03 * error;
      require(period >= 18 && period <= 22, "symbol clock outside limits");
      pos += period - .6 * error;
    } else
      pos += 20;
    return phases;
  }
  void finish(bool v2) {
    require(signal.frames >= pos - 2 &&
                signal.frames <= pos + (adaptive ? 12000 : 0),
            "truncated end or excessive trailing PCM");
    for (size_t idx = std::max(0., ceil(pos) + (adaptive ? 1 : 0));
         idx < signal.frames;) {
      Pair energy{};
      int count = 0;
      for (; idx < signal.frames && count < 20; idx++, count++) {
        auto pair = signal.sample(idx);
        for (int side = 0; side < 2; side++) {
          energy[side] += pair[side] * pair[side];
          if (!v2)
            require(std::abs(pair[side]) <= 512, "unexpected signal after end");
        }
      }
      require(std::max(energy[0], energy[1]) <= count * 512. * 512,
              "unexpected signal after end");
    }
  }
};
struct Reader {
  Clock &clock;
  std::array<int, 2> previous;
  explicit Reader(Clock &input) : clock(input), previous(input.symbol()) {}
  Halves read(size_t count) {
    Halves result{Bytes(count), Bytes(count)};
    for (size_t idx = 0; idx < count; idx++)
      for (int part = 0; part < 4; part++) {
        auto phases = clock.symbol();
        for (int side = 0; side < 2; side++)
          result[side][idx] = (result[side][idx] << 2) |
                              step[(phases[side] - previous[side] + 4) % 4];
        previous = phases;
      }
    return result;
  }
};
struct Packet {
  int kind, slot;
  unsigned group, seq;
  Bytes stream, body;
  double start, end;
};
struct Scanner {
  const Signal &signal;
  size_t cursor = 0;
  int rejected = 0;
  std::optional<Packet> next() {
    int quiet = 0;
    while (cursor + 40 < signal.frames) {
      auto start = cursor;
      Pair energy{};
      for (int idx = 0; idx < 20; idx++) {
        auto pair = signal.sample(cursor++);
        for (int side = 0; side < 2; side++)
          energy[side] += pair[side] * pair[side];
      }
      if (std::max(energy[0], energy[1]) <= 20 * 512. * 512) {
        quiet += 20;
        continue;
      }
      bool armed = quiet >= 160;
      quiet = 0;
      if (!armed)
        continue;
      for (size_t candidate = start >= 20 ? start - 20 : 0;
           candidate < start + 20; candidate++) {
        auto pair = signal.sample(candidate);
        if (std::min(std::abs(pair[0]), std::abs(pair[1])) <= 512 ||
            !carrier(signal, candidate))
          continue;
        Clock clock{signal, double(candidate), 20, true};
        try {
          Reader reader(clock);
          // A dropout can end inside the next packet's training carrier.
          // Acquire the sync word on both channels rather than assuming all
          // training symbols survived. Header, packet and end checks still
          // apply.
          uint64_t wanted = 0;
          for (auto byte : sync2)
            wanted = (wanted << 8) | byte;
          std::array<uint64_t, 2> rolling{};
          bool synced = false;
          for (int count = 1; count <= 102; ++count) {
            auto phases = clock.symbol();
            for (int side : {0, 1})
              rolling[side] =
                  (rolling[side] << 2) |
                  step[(phases[side] - reader.previous[side] + 4) % 4];
            reader.previous = phases;
            if (count >= 32 && rolling[0] == wanted && rolling[1] == wanted) {
              synced = true;
              break;
            }
          }
          require(synced, "v2 sync rejected");
          auto headers = reader.read(26);
          Halves raw;
          for (int side = 0; side < 2; side++) {
            auto &header = headers[side];
            raw[side] = slice(header, 0, 22);
            require(crc(raw[side]) == get(header, 22, 4) && raw[side][0] == 2 &&
                        raw[side][1] == side,
                    "v2 header rejected");
          }
          auto header = raw[0];
          header[1] = 1;
          require(header == raw[1], "channel headers disagree");
          int kind = header[2], slot = header[3];
          unsigned size = get(header, 16, 2), seq = get(header, 18, 4);
          require(kind <= 3 && slot <= 4 && seq < 32784 &&
                      size == ((kind == 0 || kind == 3) ? 41u : 1028u),
                  "invalid v2 dimensions");
          auto halves = reader.read((size + 1) / 2 + 4);
          for (int side = 0; side < 2; side++) {
            auto &half = halves[side];
            auto expected = get(half, half.size() - 4, 4);
            half.resize(half.size() - 4);
            append(raw[side], half);
            require(crc(raw[side]) == expected, "v2 packet CRC mismatch");
          }
          cursor = ceil(clock.pos);
          return Packet{kind,
                        slot,
                        unsigned(get(header, 12, 4)),
                        seq,
                        slice(header, 4, 12),
                        join(halves, size),
                        double(candidate),
                        clock.pos};
        } catch (const Error &) {
          rejected++;
          cursor = std::max(cursor, size_t(ceil(clock.pos)));
          break;
        }
      }
    }
    return {};
  }
};
Decoded v1decode(const Signal &signal, bool recover) {
  double pos = 0;
  if (recover) {
    while (pos < signal.frames && pos <= 2 * rate) {
      auto pair = signal.sample(pos);
      if (std::min(std::abs(pair[0]), std::abs(pair[1])) > 512 &&
          carrier(signal, pos))
        break;
      pos++;
    }
  } else
    require(signal.frames % 20 == 0, "unaligned v1 PCM");
  Clock clock{signal, pos, 20, recover};
  Decoded result;
  bool short_block = false;
  for (unsigned seq = 0;; seq++) {
    Reader reader(clock);
    auto headers = reader.read(17);
    for (int side = 0; side < 2; side++)
      require(std::equal(sync1.begin(), sync1.end(), headers[side].begin()) &&
                  headers[side][8] == 1 && headers[side][9] == side &&
                  get(headers[side], 11, 4) == seq,
              "v1 header or sequence mismatch");
    int kind = headers[0][10];
    size_t count = get(headers[0], 15, 2);
    require(kind == headers[1][10] && count == get(headers[1], 15, 2) &&
                ((kind == 0 && count > 0 && count <= 1024 && !short_block &&
                  result.bytes.size() + count <= limit) ||
                 (kind == 1 && count == 0)),
            "invalid v1 packet");
    auto halves = reader.read((kind ? 12 : (count + 1) / 2) + 4);
    for (int side = 0; side < 2; side++) {
      auto &half = halves[side];
      auto expected = get(half, half.size() - 4, 4);
      half.resize(half.size() - 4);
      auto header = slice(headers[side], 8, 17);
      append(header, half);
      require(crc(header) == expected, "v1 CRC mismatch");
    }
    if (kind) {
      Bytes end;
      put(end, result.bytes.size(), 8);
      put(end, crc(result.bytes), 4);
      require(halves[0] == end && halves[1] == end, "invalid v1 end record");
      clock.finish(false);
      result.report = {{"payload_bytes", result.bytes.size()},
                       {"audio_frames", signal.frames}};
      return result;
    }
    append(result.bytes, join(halves, count));
    short_block = count < 1024;
  }
}
} // namespace
void encode(Writer &writer, const Bytes &data, int version, bool fec) {
  require(data.size() <= limit, "payload exceeds limit");
  if (version == 1) {
    unsigned seq = 0;
    for (size_t start = 0;; start += 1024, seq++) {
      bool ending = start >= data.size();
      size_t count = ending ? 0 : std::min<size_t>(1024, data.size() - start);
      Halves halves;
      if (ending) {
        put(halves[0], data.size(), 8);
        put(halves[0], crc(data), 4);
        halves[1] = halves[0];
      } else
        halves = split(slice(data, start, start + count));
      for (int side = 0; side < 2; side++) {
        Bytes header{1, uint8_t(side), uint8_t(ending)};
        put(header, seq, 4);
        put(header, count, 2);
        append(header, halves[side]);
        checksum(header);
        halves[side] = sync1;
        append(halves[side], header);
      }
      transmit(writer, halves, false);
      if (ending)
        return;
    }
  }
  Bytes hash = digest(data), manifest;
  put(manifest, data.size(), 8);
  append(manifest, hash);
  manifest.push_back(fec);
  unsigned seq = 0;
  for (auto [kind, group, slot] : schedule(data.size(), fec)) {
    Bytes body = manifest;
    if (kind == 1)
      body = sealed(data, group * 4 + slot);
    if (kind == 2) {
      body.assign(1028, 0);
      for (unsigned idx = group * 4;
           idx < (group + 1) * 4 && idx * 1024 < data.size(); idx++)
        xor_into(body, sealed(data, idx));
    }
    auto halves = split(body);
    for (int side = 0; side < 2; side++) {
      Bytes header{2, uint8_t(side), uint8_t(kind), uint8_t(slot)};
      append(header, slice(hash, 0, 8));
      put(header, group, 4);
      put(header, body.size(), 2);
      put(header, seq, 4);
      Bytes prefix = header;
      checksum(prefix);
      append(header, halves[side]);
      auto tail = crc(header);
      append(prefix, halves[side]);
      put(prefix, tail, 4);
      halves[side] = sync2;
      append(halves[side], prefix);
    }
    transmit(writer, halves, true);
    seq++;
  }
  writer.silence(576);
}
Json scan(const Signal &signal) {
  Scanner scanner{signal};
  Json packets = Json::array();
  while (auto packet = scanner.next()) {
    require(packets.size() < 32784, "too many packets");
    packets.push_back({{"sequence", packet->seq},
                       {"kind", packet->kind},
                       {"group", packet->group},
                       {"slot", packet->slot},
                       {"start", packet->start / rate},
                       {"end", packet->end / rate}});
  }
  return {{"packets", packets},
          {"rejected_candidates", scanner.rejected},
          {"audio_frames", signal.frames},
          {"complete_payload_verified", false}};
}
Decoded decode(const Signal &signal, int version, bool recover) {
  if (version == 1)
    return v1decode(signal, recover);
  Scanner scanner{signal};
  Bytes manifest, hash;
  std::vector<Slot> expected;
  std::vector<std::optional<Packet>> seen;
  size_t total = 0;
  int last = -1;
  double first = 0;
  bool fec = false;
  while (auto packet = scanner.next()) {
    if (manifest.empty()) {
      require(packet->kind == 0 && packet->seq <= 1,
              "missing v2 start manifest");
      manifest = packet->body;
      auto length = get(manifest, 0, 8);
      require(length <= limit && manifest[40] <= 1, "invalid v2 manifest");
      total = length;
      hash = slice(manifest, 8, 40);
      fec = manifest[40];
      expected = schedule(total, fec);
      seen.resize(expected.size());
      first = packet->end;
    }
    require(int(packet->seq) > last && packet->seq < expected.size() &&
                expected[packet->seq] ==
                    Slot(packet->kind, packet->group, packet->slot) &&
                packet->stream == slice(hash, 0, 8),
            "invalid v2 order, identity or schedule");
    last = packet->seq;
    int kind = packet->kind;
    if (kind == 0 || kind == 3)
      require(packet->body == manifest, "manifest disagreement");
    double end = packet->end;
    seen[last] = std::move(packet);
    if (kind != 3)
      continue;
    Clock{signal, end, 20, true}.finish(true);
    unsigned blocks = (total + 1023) / 1024;
    std::vector<const Packet *> shards(((blocks + 3) / 4) * 5);
    Json missing = Json::array(), arrivals = Json::array();
    for (size_t idx = 0; idx < seen.size(); idx++) {
      if (!seen[idx])
        missing.push_back(idx);
      else if (seen[idx]->kind == 1 || seen[idx]->kind == 2)
        shards[5 * seen[idx]->group + seen[idx]->slot] = &*seen[idx];
    }
    Decoded result;
    int repairs = 0;
    for (unsigned base = 0; base < blocks; base += 4) {
      unsigned count = std::min(4u, blocks - base);
      auto group = shards.data() + 5 * (base / 4);
      int absent = -1;
      Bytes parity(1028, 0);
      double latest = 0;
      for (unsigned slot = 0; slot < count; slot++) {
        if (!group[slot]) {
          require(absent == -1, "unrecoverable v2 group");
          absent = slot;
        } else {
          xor_into(parity, group[slot]->body);
          latest = std::max(latest, group[slot]->end);
        }
      }
      if (absent >= 0) {
        require(fec && group[4], "missing parity for lost data");
        xor_into(parity, group[4]->body);
        latest = std::max(latest, group[4]->end);
        repairs++;
      } else if (group[4])
        require(group[4]->body == parity, "parity mismatch");
      for (unsigned slot = 0; slot < count; slot++) {
        bool reconstructed = int(slot) == absent;
        const Bytes &block = reconstructed ? parity : group[slot]->body;
        size_t offset = result.bytes.size(),
               size = std::min<size_t>(1024, total - offset);
        require(std::all_of(block.begin() + size, block.begin() + 1024,
                            [](auto byte) { return byte == 0; }),
                "nonzero shard padding");
        Bytes body = slice(block, 0, size), tag;
        put(tag, base + slot, 4);
        put(tag, size, 2);
        append(tag, body);
        require(crc(tag) == get(block, 1024, 4), "v2 data checksum mismatch");
        append(result.bytes, body);
        arrivals.push_back(
            {{"block", base + slot},
             {"offset", offset},
             {"bytes", size},
             {"seconds", (reconstructed ? latest : group[slot]->end) / rate},
             {"reconstructed", reconstructed}});
      }
    }
    require(result.bytes.size() == total && digest(result.bytes) == hash,
            "v2 payload digest mismatch");
    result.report = {{"payload_bytes", total},
                     {"audio_frames", signal.frames},
                     {"repaired_blocks", repairs},
                     {"missing_packets", missing},
                     {"rejected_candidates", scanner.rejected},
                     {"arrivals", arrivals},
                     {"first_packet_seconds", first / rate},
                     {"end_record_seconds", end / rate}};
    return result;
  }
  throw Error("missing verified v2 end record");
}
} // namespace ea

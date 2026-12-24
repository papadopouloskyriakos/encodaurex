#include "bench.hpp"
#include <chrono>
#include <map>
#include <optional>
#include <thread>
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
Reception receive(const Signal &signal) {
  Scanner scanner{signal};
  Bytes manifest, hash;
  std::vector<Slot> expected;
  std::vector<std::optional<Packet>> seen;
  size_t total = 0;
  int last = -1;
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
    return {std::move(seen), std::move(manifest), signal.frames,
            scanner.rejected};
  }
  throw Error("missing verified v2 end record");
}
Bytes verified_block(const Bytes &block, size_t index, size_t total) {
  require(block.size() == 1028 && index * 1024 < total, "invalid block bounds");
  size_t size = std::min<size_t>(1024, total - index * 1024);
  require(std::all_of(block.begin() + size, block.begin() + 1024,
                      [](auto byte) { return byte == 0; }),
          "nonzero shard padding");
  Bytes body = slice(block, 0, size), tag;
  put(tag, index, 4);
  put(tag, size, 2);
  append(tag, body);
  require(crc(tag) == get(block, 1024, 4), "v2 data checksum mismatch");
  return body;
}
Decoded assemble(const Reception &rx) {
  const auto &seen = rx.seen;
  size_t total = get(rx.manifest, 0, 8);
  auto hash = slice(rx.manifest, 8, 40);
  bool fec = rx.manifest[40];
  double first = (seen.front() ? seen.front() : seen.at(1))->end,
         end = seen.back()->end;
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
      append(result.bytes, verified_block(block, base + slot, total));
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
                   {"audio_frames", rx.frames},
                   {"repaired_blocks", repairs},
                   {"missing_packets", missing},
                   {"rejected_candidates", rx.rejected},
                   {"arrivals", arrivals},
                   {"first_packet_seconds", first / rate},
                   {"end_record_seconds", end / rate}};
  return result;
}
Decoded decode(const Signal &signal, int version, bool recover) {
  return version == 1 ? v1decode(signal, recover) : assemble(receive(signal));
}
Json stream_transport(const std::function<void(const Bytes &)> &render) {
  Json report = {{"final_integrity", false}, {"source", "Tape-paced WAV"}};
  try {
    std::array<uint8_t, 44> header;
    require(fread(header.data(), 1, header.size(), stdin) == header.size(),
            "short live WAV header");
    auto field = [&](size_t offset, size_t count) {
      uint64_t value = 0;
      for (size_t idx = 0; idx < count; idx++)
        value |= uint64_t(header[offset + idx]) << (8 * idx);
      return value;
    };
    size_t size = field(40, 4);
    require(
        !memcmp(header.data(), "RIFF", 4) &&
            !memcmp(header.data() + 8, "WAVEfmt ", 8) &&
            !memcmp(header.data() + 36, "data", 4) &&
            field(4, 4) == 36 + size && field(16, 4) == 16 &&
            field(20, 2) == 1 && field(22, 2) == 2 && field(24, 4) == rate &&
            field(28, 4) == 4 * rate && field(32, 2) == 4 &&
            field(34, 2) == 16 && size % 4 == 0 && size > 0 &&
            size <= 4 * rate * 120,
        "expected a canonical 48 kHz stereo PCM16 carrier up to 120 seconds");
    Reception rx;
    std::vector<Slot> slots;
    std::vector<Bytes> blocks;
    std::vector<Bytes> parity_inputs;
    report["live_repairs"] = Json::array();
    Bytes prefix;
    size_t total = 0, contiguous = 0, frames = 0, quiet = 0, origin = 0;
    int last = -1;
    bool ended = false;
    std::vector<std::array<int16_t, 2>> burst;
    auto flush = [&] {
      if (burst.empty())
        return;
      Signal signal{burst.size(), [&](size_t idx) -> Pair {
                      return {double(burst[idx][0]), double(burst[idx][1])};
                    }};
      auto packet = Scanner{signal}.next();
      if (packet) {
        if (rx.manifest.empty()) {
          require(packet->kind == 0 && packet->seq <= 1,
                  "missing live start manifest");
          rx.manifest = packet->body;
          total = get(rx.manifest, 0, 8);
          require(total > 0 && total <= limit && rx.manifest[40] <= 1,
                  "invalid live manifest");
          slots = schedule(total, rx.manifest[40]);
          rx.seen.resize(slots.size());
          blocks.resize((total + 1023) / 1024);
          parity_inputs.resize(blocks.size());
        }
        require(int(packet->seq) > last && packet->seq < slots.size() &&
                    slots[packet->seq] ==
                        Slot(packet->kind, packet->group, packet->slot) &&
                    packet->stream == slice(rx.manifest, 8, 16),
                "live packet schedule or identity changed");
        if (packet->kind == 0 || packet->kind == 3)
          require(packet->body == rx.manifest, "live manifest disagreement");
        if (packet->kind == 3) {
          Clock{signal, packet->end, 20, true}.finish(true);
          ended = true;
        }
        if (packet->kind == 1) {
          size_t index = packet->group * 4 + packet->slot;
          blocks[index] = verified_block(packet->body, index, total);
          parity_inputs[index] = packet->body;
        } else if (packet->kind == 2) {
          auto parity = packet->body;
          size_t begin = packet->group * 4, missing = 0, absent = 0;
          for (size_t index = begin; index < std::min(blocks.size(), begin + 4);
               index++) {
            if (parity_inputs[index].empty()) {
              missing++;
              absent = index;
            } else
              xor_into(parity, parity_inputs[index]);
          }
          if (missing == 1) {
            blocks[absent] = verified_block(parity, absent, total);
            report["live_repairs"].push_back(
                {{"block", absent}, {"tape_seconds", double(frames) / rate}});
          }
        }
        last = packet->seq;
        packet->start += origin;
        packet->end += origin;
        rx.seen[last] = std::move(packet);
        size_t before = prefix.size();
        while (contiguous < blocks.size() && !blocks[contiguous].empty()) {
          append(prefix, blocks[contiguous++]);
        }
        if (before != prefix.size())
          render(prefix);
      } else
        ++rx.rejected;
      burst.clear();
    };
    using ClockType = std::chrono::steady_clock;
    auto start = ClockType::now();
    std::array<std::array<int16_t, 2>, 480> block;
    while (frames < size / 4) {
      size_t count = std::min(block.size(), size / 4 - frames);
      require(fread(block.data(), 4, count, stdin) == count,
              "truncated live WAV");
      std::this_thread::sleep_until(
          start +
          std::chrono::microseconds((frames + count) * 1000000ULL / rate));
      for (size_t idx = 0; idx < count; idx++, frames++) {
        auto sample = block[idx];
        bool silent = std::max(abs(int(sample[0])), abs(int(sample[1]))) <= 512;
        if (ended) {
          require(silent && double(frames) <= rx.seen.back()->end + 12000,
                  "unexpected audio after live end");
          continue;
        }
        if (burst.empty() && silent) {
          ++quiet;
          continue;
        }
        if (burst.empty()) {
          size_t pre = std::min<size_t>(quiet, 576);
          origin = frames - pre;
          burst.resize(pre);
        }
        burst.push_back(sample);
        quiet = silent ? quiet + 1 : 0;
        require(burst.size() <= rate * 2, "live burst exceeds bounded window");
        if (quiet >= 240)
          flush();
      }
    }
    flush();
    require(fgetc(stdin) == EOF && !ferror(stdin),
            "unexpected live WAV trailer");
    require(ended, "missing verified live end");
    rx.frames = frames;
    auto final = assemble(rx);
    require(prefix == final.bytes, "live prefix differs from final recovery");
    report.update(final.report);
    report["final_integrity"] = true;
  } catch (const std::exception &error) {
    report["reason"] = error.what();
  }
  return report;
}
} // namespace ea

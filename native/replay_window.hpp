#pragma once
#include "bench.hpp"
namespace ea {
class ReplayWindow {
  size_t frames = 0, fill = 0, run = 0, begin = 0, first = 0, middle = 0,
         end = 0;
  int previous = 0;
  std::array<int16_t, 960> block{};
  void inspect() {
    std::array<int, 2> crossings{};
    Pair energy{};
    for (size_t idx = 0; idx < 480; ++idx)
      for (int side : {0, 1}) {
        int sample = block[2 * idx + side];
        energy[side] += double(sample) * sample;
        if (idx && sample > 0 && block[2 * idx + side - 2] <= 0)
          ++crossings[side];
      }
    int side = energy[0] >= energy[1] ? 0 : 1, count = crossings[side],
        kind = 0;
    if (energy[side] > 480 * 14 * 14)
      kind = count >= 8 && count <= 11    ? 1
             : count >= 13 && count <= 17 ? 2
             : count >= 20 && count <= 26 ? 3
                                          : 0;
    if (kind != previous) {
      if (run >= 39 && run <= 60) {
        if (previous == 1 && begin <= 20 * rate && (!first || !middle)) {
          first = begin + 1;
          middle = 0;
        }
        if (previous == 2 && first && begin + 1 > first &&
            begin + 1 - first >= rate * .62 && begin + 1 - first <= rate * .78)
          middle = begin + 1;
        if (previous == 3 && middle && begin + 1 - first >= rate * 8.8 &&
            begin + 1 - first <= rate * 10.4)
          end = frames - 480;
      }
      run = 0;
      begin = frames - 480;
      previous = kind;
    }
    ++run;
  }

public:
  bool feed(const int16_t *pcm, size_t count) {
    for (size_t idx = 0; idx < count; ++idx) {
      block[fill++] = *pcm++;
      block[fill++] = *pcm++;
      ++frames;
      if (fill == block.size()) {
        inspect();
        fill = 0;
      }
    }
    return (end && frames >= end + rate / 2) ||
           (!first && frames >= rate * 21) || frames >= rate * 32;
  }
  bool complete() const { return end != 0; }
};
void salvage_replay(const Path &dir);
} // namespace ea

#pragma once
#include "container.hpp"

namespace ea::benchmark {
struct Options {
  Path model, output;
  Json trials = Json::array();
  int threads = 1;
  double start = 62, stop = 70;
  bool codec = false, paced = false, a76 = false;
};
struct Engine {
  Json settings;
  int observed_before = -1, observed_after = -1;
  virtual std::vector<float> decode(const Bytes &, const Part &,
                                    size_t books) = 0;
  virtual ~Engine() = default;
};
using Factory = std::function<std::unique_ptr<Engine>(const Options &)>;
Options arguments(int argc, char **argv, bool codec);
int guarded(const Options &, const Factory &,
            const std::function<double()> &sensor);
int run(int argc, char **argv, bool codec, const Factory &);
std::unique_ptr<Engine> inference_engine(const Options &);
std::unique_ptr<Engine> codec_engine(const Options &);
} // namespace ea::benchmark

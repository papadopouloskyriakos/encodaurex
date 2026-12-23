#include "benchmark.hpp"
int main(int argc, char **argv) {
#ifdef EA_CODEC_BENCHMARK
  return ea::benchmark::run(argc, argv, true, ea::benchmark::codec_engine);
#else
  return ea::benchmark::run(argc, argv, false, ea::benchmark::inference_engine);
#endif
}

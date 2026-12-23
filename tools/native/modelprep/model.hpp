#pragma once
#include "bench.hpp"
#include <map>

namespace ea::model {
inline constexpr char checkpoint[] =
    "7e698e3eb4399126705ace95fd10d59cfdfdfc92e741787b0d6af0da81bc0961";
using Shape = std::vector<int64_t>;
using Weights = std::map<int, std::string>;
inline void require(bool ok, const std::string &message) {
  if (!ok)
    throw Error(message);
}
Weights read_weights(const Path &path);
std::string sha(const Bytes &bytes);
std::string contract(bool encoder);
std::string graph(const Weights &, bool encoder, bool phase);
std::pair<std::string, std::string>
split_graphs(const Weights &, const std::string &normalization, bool phase);
Json verify(const Weights &, const std::string &model, bool encoder,
            const Path &runtime, const Path &work);
Json verify_split(const Weights &, const std::pair<std::string, std::string> &,
                  const Path &runtime);
} // namespace ea::model

#include "container.hpp"
#include "system.hpp"
#include <iostream>
namespace {
using namespace ea;
Bytes header(std::string meta) {
  auto size = meta.size();
  Bytes bytes{'E', 'C', 'D', 'C', 0, 0, 0, uint8_t(size >> 8), uint8_t(size)};
  bytes.insert(bytes.end(), meta.begin(), meta.end());
  return bytes;
}
template <class Fn> void refuses(Fn fn) {
  try {
    fn();
  } catch (const std::exception &) {
    return;
  }
  throw Error("invalid input accepted");
}
void run() {
  Json meta = {{"m", "encodec_48khz"}, {"al", 1}, {"nc", 2}, {"lm", false}};
  auto good = header(meta.dump());
  auto offset = good.size();
  good.insert(good.end(), {0x3f, 0x80, 0, 0, 0xff, 0x07, 0x08});
  auto parsed = inspect(good);
  auto codes = unpack_codes(good, parsed.frames.front(), 2);
  require(codes == std::vector<int64_t>{1023, 513, 0, 0},
          "incorrect packed index or ordering");
  for (const auto &bad :
       {Json{{"al", false}}, Json{{"al", -1}},
        Json{{"al", 48000LL * 3600 * 6 + 1}}, Json{{"nc", 1}},
        Json{{"lm", true}}, Json{{"m", "other"}}, Json{{"other", true}}}) {
    auto changed = meta;
    changed.update(bad);
    auto bytes = header(changed.dump());
    bytes.insert(bytes.end(), good.begin() + offset, good.end());
    refuses([&] { inspect(bytes); });
  }
  for (auto bits : {0x7f800000u, 0x7fc00000u, 0xbf800000u}) {
    auto bytes = good;
    for (size_t index = 0; index < 4; ++index)
      bytes[offset + index] = uint8_t(bits >> (24 - 8 * index));
    refuses([&] { inspect(bytes); });
  }
  for (size_t size = 0; size < good.size(); ++size) {
    Bytes bytes(good.begin(), good.begin() + size);
    refuses([&] { inspect(bytes); });
  }
  auto bytes = good;
  bytes.back() |= 0xf0;
  refuses([&] { inspect(bytes); });
  bytes = good;
  bytes.push_back(0);
  refuses([&] { inspect(bytes); });
  auto duplicate =
      header(R"({"m":"encodec_48khz","al":1,"nc":2,"al":1,"lm":false})");
  duplicate.insert(duplicate.end(), good.begin() + offset, good.end());
  refuses([&] { inspect(duplicate); });
  char pattern[] = "/tmp/ea-output-test-XXXXXX";
  require(mkdtemp(pattern), "fixture directory");
  Path root = pattern;
  struct Cleanup {
    Path path;
    ~Cleanup() {
      std::error_code error;
      std::filesystem::remove_all(path, error);
    }
  } cleanup{root};
  auto path = root / "output";
  {
    Output pending(path);
    pending.write("test", 4);
    ea::safety::store(path, "another writer");
    refuses([&] { pending.commit(); });
  }
  require(ea::safety::contents(path) == "another writer",
          "racing publication overwrote output");
  auto dangling = root / "dangling";
  std::filesystem::create_symlink(root / "missing", dangling);
  refuses([&] {
    Output out(dangling);
    out.commit();
  });
  require(std::filesystem::is_symlink(dangling) &&
              !std::filesystem::exists(root / "missing"),
          "dangling output replaced");
}
} // namespace
int main() {
  try {
    run();
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}

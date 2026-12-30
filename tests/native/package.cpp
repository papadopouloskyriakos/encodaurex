#include <array>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <string>
#include <unistd.h>

namespace fs = std::filesystem;
namespace {
void require(bool ok, const std::string &message) {
  if (!ok)
    throw std::runtime_error(message);
}
void audit(const fs::path &root) {
  require(fs::is_directory(root),
          "expected freshly installed complete native package");
  std::set<std::string> needed = {"bin/encodaurex",
                                  "bin/encodaurex-play",
                                  "bin/encodaurex-profile",
                                  "bin/encodaurex-profile-receipt",
                                  "bin/encodaurex-thermal-probe",
                                  "bin/encodaurex-check-viplite",
                                  "bin/encodaurex-benchmark-inference",
                                  "lib/libencodaurex-decode.so",
                                  "libexec/bench-io",
                                  "libexec/encodaurex-isolated-s32",
                                  "libexec/encodaurex-frequency-lease",
                                  "libexec/encodaurex-thermal-lease",
                                  "libexec/encodaurex-npu-guard",
                                  "share/encodaurex/index.html",
                                  "share/encodaurex/bench.css",
                                  "share/encodaurex/bench.js",
                                  "share/encodaurex/mark-on-dark.svg",
                                  "LICENSE"};
#ifdef EA_AUDIT_MODEL_TOOLS
  needed.insert({"bin/encodaurex-export", "bin/encodaurex-partition",
                 "bin/encodaurex-benchmark-codec"});
#endif
#ifdef EA_AUDIT_OVERLAY
  needed.insert("bin/encodaurex-check-overlay");
#endif
  for (auto &entry : fs::recursive_directory_iterator(root)) {
    auto path = entry.path();
    auto relative = path.lexically_relative(root).generic_string();
    require(!entry.is_symlink(),
            "unexpected symlink in fresh package: " + relative);
    if (entry.is_directory())
      continue;
    require(entry.is_regular_file(), "unexpected special file: " + relative);
    std::ifstream input(path, std::ios::binary);
    std::array<char, 4> header{};
    input.read(header.data(), 4);
    require(input.gcount() == 4,
            "empty or truncated installed file: " + relative);
    if (relative.starts_with("bin/") || relative.starts_with("libexec/") ||
        relative.starts_with("lib/")) {
      require(std::string_view(header.data(), 4) == "\x7f"
                                                    "ELF",
              "non-ELF installed program: " + relative);
      if (!relative.starts_with("lib/"))
        require(access(path.c_str(), X_OK) == 0, "not executable: " + relative);
    } else
      require(needed.contains(relative),
              "unexpected support file: " + relative);
    needed.erase(relative);
  }
  if (!needed.empty())
    throw std::runtime_error("missing installed file: " + *needed.begin());
}
} // namespace
int main(int argc, char **argv) {
  try {
    require(argc == 2,
            "usage: encodaurex-package-test EMPTY_PREFIX_AFTER_NATIVE_INSTALL");
    audit(fs::absolute(argv[1]));
    std::cout << "Installed native package passed the file audit.\n";
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}

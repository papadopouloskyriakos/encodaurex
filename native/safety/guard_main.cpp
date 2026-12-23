#include "system.hpp"
int guard_entry(int, char **, const ea::safety::Path &,
                const ea::safety::Path &);
int main(int argc, char **argv) {
  if (!geteuid()) {
    std::cerr << "guard must not run as root\n";
    return 1;
  }
  return guard_entry(argc, argv, "/sys", "/proc");
}

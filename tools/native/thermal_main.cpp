#include "thermal_probe.hpp"
int main(int argc, char **argv) {
  try {
    bool inventory = false;
    int seconds = 120;
    for (int index = 1; index < argc; ++index) {
      std::string option = argv[index];
      if (option == "--inventory")
        inventory = true;
      else if (option == "--seconds" && index + 1 < argc)
        seconds = ea::safety::integer(argv[++index]);
      else
        throw std::runtime_error("usage: encodaurex-thermal-probe "
                                 "[--inventory] [--seconds 10..600]");
    }
    ea::safety::check(seconds >= 10 && seconds <= 600,
                      "seconds must be between 10 and 600");
    ea::probe::LinuxTree tree{"/sys", "/proc"};
    auto report =
        inventory ? tree.inventory() : ea::probe::window(tree, seconds);
    std::cout << report.dump(-1, ' ', false,
                             ea::probe::Json::error_handler_t::replace)
              << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << error.what() << '\n';
    return 1;
  }
}

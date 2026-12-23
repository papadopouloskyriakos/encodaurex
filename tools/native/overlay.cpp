#include "bench.hpp"
#include <iostream>
#include <libfdt.h>
#include <map>
#include <set>

namespace {
using namespace ea;
using Props = std::map<std::string, std::string>;
using Tree = std::map<std::string, Props>;
using Strings = std::vector<std::string>;
using Words = std::vector<uint32_t>;
const std::string soc = "/soc@3000000", twi = soc + "/twi@2517000",
                  cpu = soc + "/i2s0_plat@2532000", card = soc + "/i2s0_mach",
                  cpu_link = card + "/soundcard-mach,cpu",
                  codec_link = card + "/soundcard-mach,codec",
                  codec = twi + "/codec@1a",
                  sleep_pins =
                      soc + "/pinctrl@2000000/mic-ultra-i2s0-sleep-pins",
                  clock_path = "/mic-ultra-mclk",
                  pin_test = soc + "/pinctrl_test@2000000";
const std::set<std::string> wanted = {"PB4", "PB5",  "PB6", "PB7",
                                      "PB8", "PJ22", "PJ23"};
std::string parent(const std::string &path) {
  auto cut = path.rfind('/');
  return path == "/" ? "" : cut == 0 ? "/" : path.substr(0, cut);
}
Tree read(const Bytes &bytes) {
  require(bytes.size() >= 40 &&
              fdt_check_full(bytes.data(), bytes.size()) == 0 &&
              fdt_version(bytes.data()) == 17,
          "invalid FDT layout");
  auto *fdt = bytes.data();
  Tree nodes;
  int depth = 0, offset = -1;
  Strings paths;
  while ((offset = fdt_next_node(fdt, offset, &depth)) >= 0 && depth >= 0) {
    int length = 0;
    auto name = fdt_get_name(fdt, offset, &length);
    require(name && length >= 0, "invalid FDT name");
    std::string node(name, length);
    require(node.find('/') == node.npos, "invalid node path");
    std::string path;
    if (offset == 0) {
      require(node.empty(), "expected root");
      path = "/";
      paths = {path};
    } else {
      int ancestor = fdt_parent_offset(fdt, offset);
      require(ancestor >= 0 && !node.empty(), "missing node parent");
      int actual_depth = fdt_node_depth(fdt, offset);
      require(actual_depth > 0 && size_t(actual_depth) <= paths.size(),
              "invalid depth");
      paths.resize(actual_depth);
      path = paths.back();
      if (path != "/")
        path += '/';
      path += node;
      paths.push_back(path);
    }
    require(!nodes.contains(path), "duplicate FDT node");
    auto &props = nodes[path];
    int property;
    fdt_for_each_property_offset(property, fdt, offset) {
      const char *key = nullptr;
      const char *value = static_cast<const char *>(
          fdt_getprop_by_offset(fdt, property, &key, &length));
      require(value && key && *key && length >= 0 && !props.contains(key),
              "invalid or duplicate FDT property");
      props.emplace(key, std::string(value, length));
    }
    require(property == -FDT_ERR_NOTFOUND, "invalid properties");
  }
  require(nodes.contains("/"), "missing root node");
  return nodes;
}
std::string get(const Tree &tree, const std::string &path,
                const std::string &key) {
  auto node = tree.find(path);
  if (node == tree.end())
    return {};
  auto property = node->second.find(key);
  return property == node->second.end() ? "" : property->second;
}
Words cells(const std::string &raw) {
  require(raw.size() % 4 == 0, "unaligned cells");
  Words result;
  for (size_t offset = 0; offset < raw.size(); offset += 4) {
    uint32_t word = 0;
    for (unsigned index = 0; index < 4; ++index)
      word = word * 256 + static_cast<unsigned char>(raw[offset + index]);
    result.push_back(word);
  }
  return result;
}
Strings strings(const std::string &raw) {
  Strings result;
  for (size_t offset = 0; offset < raw.size();) {
    auto end = raw.find('\0', offset);
    require(end != raw.npos, "unterminated string list");
    result.emplace_back(raw.substr(offset, end - offset));
    offset = end + 1;
  }
  return result;
}
bool enabled(const Tree &tree, std::string path) {
  for (; !path.empty(); path = parent(path)) {
    auto &props = tree.at(path);
    if (props.contains("status")) {
      auto value = strings(props.at("status"));
      if (value != Strings{"okay"} && value != Strings{"ok"})
        return false;
    }
  }
  return true;
}
Json validate(const Tree &base, const Tree &tree) {
  auto compatible = strings(base.at("/").at("compatible"));
  require(std::find(compatible.begin(), compatible.end(), "radxa,cubie-a7z") !=
              compatible.end(),
          "wrong base board");
  const std::map<std::string, std::set<std::string>> allow = {
      {twi,
       {"status", "#address-cells", "#size-cells", "twi-supply",
        "clock-frequency", "pinctrl-names", "pinctrl-0", "pinctrl-1",
        "twi_drv_used"}},
      {cpu,
       {"status", "tdm-num", "tx-pin", "tx-pin0-chmap", "rxfifo-pinmap",
        "rxfifo-chmap", "pinctrl-used", "pinctrl-names", "pinctrl-0",
        "pinctrl-1"}},
      {card,
       {"status", "soundcard-mach,name", "soundcard-mach,format",
        "soundcard-mach,bitclock-master", "soundcard-mach,frame-master",
        "soundcard-mach,slot-num", "soundcard-mach,slot-width",
        "soundcard-mach,widgets", "soundcard-mach,routing"}},
      {cpu_link,
       {"phandle", "soundcard-mach,pll-fs", "soundcard-mach,mclk-fs"}},
      {codec_link,
       {"sound-dai", "soundcard-mach,pll-fp", "soundcard-mach,pllin-mode",
        "soundcard-mach,pllin-fs", "soundcard-mach,pllout-mode",
        "soundcard-mach,pllout-fs"}},
      {pin_test, {"status"}},
      {"/__symbols__",
       {"mic_ultra_mclk", "mic_ultra_i2s0_sleep", "mic_ultra_wm8960",
        "mic_ultra_cpu"}}};
  std::set<std::string> added, changed;
  std::map<uint32_t, std::string> handles;
  for (const auto &[path, props] : base) {
    auto &current = tree.at(path);
    for (const auto &[key, value] : props)
      require(current.contains(key), "existing property removed");
  }
  for (const auto &[path, props] : tree) {
    if (!base.contains(path))
      added.insert(path);
    else
      for (const auto &[key, value] : props)
        if (!base.at(path).contains(key) || base.at(path).at(key) != value) {
          require(allow.contains(path) && allow.at(path).contains(key),
                  "unrelated change");
          changed.insert(path + "/" + key);
        }
    if (props.contains("phandle")) {
      auto words = cells(props.at("phandle"));
      require(words.size() == 1 && words[0] && words[0] != UINT32_MAX &&
                  handles.emplace(words[0], path).second,
              "invalid or duplicate phandle");
    }
  }
  require(added == std::set<std::string>{clock_path, codec, sleep_pins} &&
              !tree.contains("/__fixups__") &&
              !tree.contains("/__local_fixups__"),
          "unexpected nodes or fixups");
  auto numeric = [&](const std::string &path, const std::string &key,
                     const Words &values) {
    require(cells(tree.at(path).at(key)) == values, "wrong numeric property");
  };
  auto text = [&](const std::string &path, const std::string &key,
                  const Strings &values) {
    require(strings(tree.at(path).at(key)) == values, "wrong string property");
  };
  auto refs = [&](const std::string &path, const std::string &key,
                  const Strings &values) {
    Strings found;
    for (auto handle : cells(tree.at(path).at(key)))
      found.push_back(handles.at(handle));
    require(found == values, "incorrect phandle reference");
  };
  auto symbol = [&](const std::string &name) {
    auto names = strings(base.at("/__symbols__").at(name));
    require(names.size() == 1, "invalid symbol");
    return names[0];
  };
  for (auto path : {twi, cpu, card, codec})
    require(enabled(tree, path), "device disabled");
  require(!enabled(tree, pin_test), "pin test active");
  text(codec, "compatible", {"wlf,wm8960"});
  numeric(codec, "reg", {26});
  numeric(codec, "#sound-dai-cells", {0});
  text(codec, "clock-names", {"mclk"});
  refs(codec, "clocks", {clock_path});
  text(clock_path, "compatible", {"fixed-clock"});
  numeric(clock_path, "#clock-cells", {0});
  numeric(clock_path, "clock-frequency", {12288000});
  for (auto &[key, value] : tree.at(codec))
    require(!key.ends_with("-supply"), "unverified codec supply");
  numeric(twi, "clock-frequency", {100000});
  numeric(twi, "twi_drv_used", {1});
  refs(twi, "twi-supply", {symbol("reg_dc1sw1")});
  refs(twi, "pinctrl-0", {symbol("twi7_pins_default")});
  refs(twi, "pinctrl-1", {symbol("twi7_pins_sleep")});
  refs(cpu, "pinctrl-0",
       {symbol("i2s0_pins_b"), symbol("i2s0_pins_c"), symbol("i2s0_pins_d"),
        symbol("i2s0_pins_e")});
  refs(cpu, "pinctrl-1", {sleep_pins});
  text(sleep_pins, "pins", {"PB5", "PB6", "PB7", "PB8"});
  text(sleep_pins, "function", {"io_disabled"});
  numeric(cpu, "tdm-num", {0});
  numeric(cpu, "tx-pin", {0});
  numeric(cpu, "tx-pin0-chmap", {0, 1});
  numeric(cpu, "rxfifo-pinmap", {0, 0});
  numeric(cpu, "rxfifo-chmap", {0, 1});
  require(!tree.at(cpu).contains("rx-pin") &&
              tree.at(cpu).at("clocks") == base.at(cpu).at("clocks"),
          "wrong CPU interface");
  text(card, "compatible", {"allwinner,sunxi-snd-mach"});
  text(card, "soundcard-mach,format", {"i2s"});
  numeric(card, "soundcard-mach,slot-num", {2});
  numeric(card, "soundcard-mach,slot-width", {32});
  refs(card, "soundcard-mach,bitclock-master", {cpu_link});
  refs(card, "soundcard-mach,frame-master", {cpu_link});
  for (auto &[key, value] : tree.at(card))
    require(key.find("inversion") == key.npos, "unexpected inversion");
  refs(cpu_link, "sound-dai", {cpu});
  refs(codec_link, "sound-dai", {codec});
  numeric(cpu_link, "soundcard-mach,pll-fs", {1});
  numeric(cpu_link, "soundcard-mach,mclk-fs", {256});
  numeric(codec_link, "soundcard-mach,pll-fp", {12288000, 12288000});
  for (auto key : {"pllin-mode", "pllin-fs", "pllout-mode", "pllout-fs"})
    numeric(codec_link, std::string("soundcard-mach,") + key,
            {std::string_view(key).starts_with("pllin") ? 1u : 0u});
  text(card, "soundcard-mach,widgets",
       {"Line", "Line In", "Headphone", "Headphone Out"});
  text(card, "soundcard-mach,routing",
       {"LINPUT3", "Line In", "RINPUT3", "Line In", "Headphone Out", "HP_L",
        "Headphone Out", "HP_R"});
  using Claim = std::array<std::string, 3>;
  std::vector<Claim> claims, expected;
  for (auto &[path, props] : tree) {
    if (!enabled(tree, path))
      continue;
    for (auto handle : cells(get(tree, path, "pinctrl-0")))
      if (handles.contains(handle)) {
        auto list = strings(get(tree, handles.at(handle), "pins"));
        for (auto &pin : std::set<std::string>(list.begin(), list.end()))
          if (wanted.contains(pin))
            claims.push_back({pin, path, "pinctrl-0"});
      }
    for (auto &[key, value] : props) {
      bool interrupt = key == "interrupts" || key == "interrupts-extended";
      if (!interrupt && key != "gpios" && !key.ends_with("-gpio") &&
          !key.ends_with("-gpios"))
        continue;
      if (value.size() % 4 && !interrupt)
        continue;
      auto spec = cells(value);
      std::string fixed;
      if (key == "gpios" && props.contains("gpio-hog"))
        fixed = parent(path);
      if (key == "interrupts") {
        auto ancestor = path;
        while (!ancestor.empty() &&
               !tree.at(ancestor).contains("interrupt-parent"))
          ancestor = parent(ancestor);
        auto refs = cells(get(tree, ancestor, "interrupt-parent"));
        if (refs.empty() || !handles.contains(refs[0]))
          continue;
        fixed = handles.at(refs[0]);
      }
      for (size_t index = 0; index < spec.size();) {
        auto provider = fixed;
        if (provider.empty()) {
          auto handle = spec[index++];
          if (!handles.contains(handle))
            break;
          provider = handles.at(handle);
        }
        auto counts = cells(get(
            tree, provider, interrupt ? "#interrupt-cells" : "#gpio-cells"));
        if (counts.empty() || counts[0] > spec.size() - index ||
            (!counts[0] && !fixed.empty()))
          break;
        if (counts[0] == 3 && provider.find("pinctrl@") != provider.npos &&
            spec[index] < 26) {
          std::string pin = "P";
          pin += char('A' + spec[index]);
          pin += std::to_string(spec[index + 1]);
          if (wanted.contains(pin))
            claims.push_back({pin, path, key});
        }
        index += counts[0];
      }
    }
  }
  std::sort(claims.begin(), claims.end());
  Json found = Json::array();
  for (auto &claim : claims)
    found.push_back(
        {{"pin", claim[0]}, {"owner", claim[1]}, {"kind", claim[2]}});
  for (auto &pin : wanted)
    if (pin != "PB4")
      expected.push_back({pin, pin.starts_with("PB") ? cpu : twi, "pinctrl-0"});
  require(claims == expected, "active pin ownership conflict");
  return {{"new_nodes", added},
          {"changed_properties", changed},
          {"active_pin_claims", found},
          {"unrelated_properties_preserved", true},
          {"unique_phandles", handles.size()},
          {"unresolved_fixups", false}};
}
std::string word(uint32_t value) {
  std::string raw(4, '\0');
  for (int index = 3; index >= 0; --index) {
    raw[index] = char(value);
    value >>= 8;
  }
  return raw;
}
std::string hash(const Bytes &data) {
  std::string text;
  for (auto byte : digest(data)) {
    text += "0123456789abcdef"[byte >> 4];
    text += "0123456789abcdef"[byte & 15];
  }
  return text;
}
Json check(int argc, char **argv) {
  require(argc == 3 ||
              (argc == 4 && std::string_view(argv[3]) == "--negative-checks"),
          "usage: encodaurex-check-overlay BASE MERGED [--negative-checks]");
  auto original = load(argv[1], 16'000'000),
       applied = load(argv[2], 16'000'000);
  auto base = read(original), merged = read(applied);
  auto result = validate(base, merged);
  if (argc == 4) {
    std::vector<std::array<std::string, 3>> mutations = {
        {codec, "reg", word(27)},
        {codec, "clocks", word(UINT32_MAX)},
        {clock_path, "clock-frequency", word(12000000)},
        {codec_link, "soundcard-mach,pllout-fs", word(1)},
        {sleep_pins, "pins",
         std::string("PB4\0", 4) + get(merged, sleep_pins, "pins")},
        {pin_test, "status", std::string("okay\0", 5)},
        {card, "soundcard-mach,routing",
         std::string("LINPUT1\0Mic Jack\0", 17)},
        {card, "soundcard-mach,slot-width", word(24)},
        {cpu, "rxfifo-chmap", word(1) + word(0)},
        {"/", "unexpected-change", "test"}};
    for (const auto &[path, key, value] : mutations) {
      auto bad = merged;
      bad[path][key] = value;
      bool refused = false;
      try {
        validate(base, bad);
      } catch (const std::exception &) {
        refused = true;
      }
      require(refused, "negative regression accepted");
    }
    result["negative_regressions_passed"] = mutations.size();
  }
  result["base_sha256"] = hash(original);
  result["merged_sha256"] = hash(applied);
  result["scope"] = "file-only structural check, no hardware validation";
  return result;
}
} // namespace
int main(int argc, char **argv) {
  try {
    std::cout << check(argc, argv).dump() << '\n';
    return 0;
  } catch (const std::exception &error) {
    std::cerr << "Overlay check failed (" << error.what() << ")\n";
    return 1;
  }
}

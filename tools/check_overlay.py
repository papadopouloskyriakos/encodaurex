"""Inspect two local DTB files without installing or activating an overlay."""

import argparse
import copy
import hashlib
import json
from pathlib import Path
import struct


def parse(data):
    if len(data) < 40:
        raise ValueError("Short FDT")
    header = struct.unpack_from(">10I", data)
    magic, total, offset, strings_offset = header[:4]
    if magic != 0xD00DFEED or total > len(data) or total < 40:
        raise ValueError("Invalid FDT header")
    if header[5] != 17 or header[6] > 17 or offset % 4:
        raise ValueError("Unsupported FDT layout")
    for start, size in ((offset, header[9]), (strings_offset, header[8])):
        if start < 40 or start + size > total:
            raise ValueError("FDT block outside file")
    if offset < strings_offset + header[8] and strings_offset < offset + header[9]:
        raise ValueError("Overlapping FDT blocks")
    strings = data[strings_offset:strings_offset + header[8]]
    end = offset + header[9]
    nodes = {}
    records = []
    stack = []
    while offset < end:
        start = offset
        if offset + 4 > end:
            raise ValueError("Short FDT token")
        token = struct.unpack_from(">I", data, offset)[0]
        offset += 4
        if token == 1:
            stop = data.index(b"\0", offset, end)
            name = data[offset:stop].decode("ascii")
            if "/" in name or (not stack and (name or nodes)) or (stack and not name):
                raise ValueError("Invalid FDT node name")
            stack.append(name)
            offset = (stop + 4) & ~3
            path = "/" + "/".join(stack[1:])
            if path in nodes or offset > end:
                raise ValueError("Invalid FDT node")
            nodes[path] = {}
        elif token == 2:
            if not stack:
                raise ValueError("Unmatched FDT end node")
            stack.pop()
        elif token == 3:
            if not stack or offset + 8 > end:
                raise ValueError("Short FDT property")
            size, name_offset = struct.unpack_from(">II", data, offset)
            offset += 8
            if name_offset >= len(strings) or offset + size > end:
                raise ValueError("FDT property outside block")
            stop = strings.index(b"\0", name_offset)
            name = strings[name_offset:stop].decode("ascii")
            path = "/" + "/".join(stack[1:])
            if not name or name in nodes[path]:
                raise ValueError("Invalid FDT property name")
            nodes[path][name] = data[offset:offset + size]
            offset = (offset + size + 3) & ~3
            if offset > end:
                raise ValueError("Short FDT property padding")
            records.append((path, name, start, offset))
        elif token == 4:
            continue
        elif token == 9:
            if stack or "/" not in nodes:
                raise ValueError("Unclosed FDT tree")
            return nodes, records
        else:
            raise ValueError("Invalid FDT token")
    raise ValueError("Missing FDT end")


def cells(value):
    if len(value) % 4:
        raise ValueError("Unaligned FDT cells")
    return list(struct.unpack(">" + "I" * (len(value) // 4), value))


def strings(value):
    if not value:
        return []
    if not value.endswith(b"\0"):
        raise ValueError("Unterminated FDT strings")
    return value[:-1].decode("ascii").split("\0")


def enabled(nodes, path):
    while path:
        if nodes.get(path, {}).get("status", b"okay\0") not in (b"okay\0", b"ok\0"):
            return False
        if path == "/":
            break
        path = path.rsplit("/", 1)[0] or "/"
    return True


def pin_claims(nodes, wanted):
    handles = {cells(props["phandle"])[0]: path for path, props in nodes.items()
               if "phandle" in props}
    claims = []

    def add_spec(path, kind, controller, values, count):
        if count == 3 and controller and "pinctrl@" in controller and len(values) >= 3:
            bank, number = values[:2]
            pin = "P" + chr(ord("A") + bank) + str(number)
            if pin in wanted:
                claims.append({"pin": pin, "owner": path, "kind": kind})

    for path, props in nodes.items():
        if not enabled(nodes, path):
            continue
        for handle in cells(props.get("pinctrl-0", b"")):
            group = handles.get(handle)
            pins = strings(nodes.get(group, {}).get("pins", b""))
            for pin in sorted(set(pins) & wanted):
                claims.append({"pin": pin, "owner": path, "kind": "pinctrl-0"})
        for key, value in props.items():
            if not (key == "gpios" or key.endswith(("-gpios", "-gpio"))):
                continue
            if len(value) % 4:
                continue
            spec = cells(value)
            if key == "gpios" and "gpio-hog" in props:
                controller = path.rsplit("/", 1)[0] or "/"
                count = cells(nodes.get(controller, {}).get("#gpio-cells", b""))
                if count and count[0] > 0:
                    for index in range(0, len(spec), count[0]):
                        add_spec(path, key, controller, spec[index:index + count[0]], count[0])
                continue
            index = 0
            while index < len(spec):
                controller = handles.get(spec[index])
                provider = nodes.get(controller, {})
                count = cells(provider.get("#gpio-cells", b""))
                if not count or len(spec) < index + 1 + count[0]:
                    break
                add_spec(path, key, controller, spec[index + 1:index + 1 + count[0]], count[0])
                index += 1 + count[0]
        if "interrupts" in props:
            ancestor = path
            while ancestor and "interrupt-parent" not in nodes.get(ancestor, {}):
                ancestor = ancestor.rsplit("/", 1)[0] if ancestor != "/" else ""
                if not ancestor and path != "/":
                    ancestor = "/" if "interrupt-parent" in nodes.get("/", {}) else ""
            parent = cells(nodes.get(ancestor, {}).get("interrupt-parent", b""))
            controller = handles.get(parent[0]) if parent else None
            count = cells(nodes.get(controller, {}).get("#interrupt-cells", b""))
            if count and count[0] > 0:
                spec = cells(props["interrupts"])
                for index in range(0, len(spec), count[0]):
                    add_spec(path, "interrupts", controller, spec[index:index + count[0]], count[0])
        spec = cells(props.get("interrupts-extended", b""))
        index = 0
        while index < len(spec):
            controller = handles.get(spec[index])
            count = cells(nodes.get(controller, {}).get("#interrupt-cells", b""))
            if not count or len(spec) < index + 1 + count[0]:
                break
            add_spec(path, "interrupts-extended", controller,
                     spec[index + 1:index + 1 + count[0]], count[0])
            index += 1 + count[0]
    return sorted(claims, key=lambda x: (x["pin"], x["owner"], x["kind"]))


SOC = "/soc@3000000"
TWI = SOC + "/twi@2517000"
CPU = SOC + "/i2s0_plat@2532000"
CARD = SOC + "/i2s0_mach"
CPU_LINK = CARD + "/soundcard-mach,cpu"
CODEC_LINK = CARD + "/soundcard-mach,codec"
CODEC = TWI + "/codec@1a"
PIO = SOC + "/pinctrl@2000000"
SLEEP = PIO + "/mic-ultra-i2s0-sleep-pins"
CLOCK = "/mic-ultra-mclk"
PIN_TEST = SOC + "/pinctrl_test@2000000"
PINS = {"PB5", "PB6", "PB7", "PB8", "PJ22", "PJ23"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate(base, merged):
    require("radxa,cubie-a7z" in strings(base["/"]["compatible"]), "Wrong base board")
    new_nodes = set(merged) - set(base)
    require(new_nodes == {CLOCK, CODEC, SLEEP}, "Unexpected new nodes")
    require(not set(base) - set(merged), "Existing node removed")
    allowed = {
        TWI: {"status", "#address-cells", "#size-cells", "twi-supply", "clock-frequency",
              "pinctrl-names", "pinctrl-0", "pinctrl-1", "twi_drv_used"},
        CPU: {"status", "tdm-num", "tx-pin", "tx-pin0-chmap", "rxfifo-pinmap",
              "rxfifo-chmap", "pinctrl-used", "pinctrl-names",
              "pinctrl-0", "pinctrl-1"},
        CARD: {"status", "soundcard-mach,name", "soundcard-mach,format",
               "soundcard-mach,bitclock-master", "soundcard-mach,frame-master",
               "soundcard-mach,slot-num", "soundcard-mach,slot-width",
               "soundcard-mach,widgets", "soundcard-mach,routing"},
        CPU_LINK: {"phandle", "soundcard-mach,pll-fs", "soundcard-mach,mclk-fs"},
        CODEC_LINK: {"sound-dai", "soundcard-mach,pll-fp", "soundcard-mach,pllin-mode",
                     "soundcard-mach,pllin-fs", "soundcard-mach,pllout-mode",
                     "soundcard-mach,pllout-fs"},
        PIN_TEST: {"status"},
        "/__symbols__": {"mic_ultra_mclk", "mic_ultra_i2s0_sleep", "mic_ultra_wm8960", "mic_ultra_cpu"},
    }
    changes = []
    for path, old in base.items():
        new = merged[path]
        require(not set(old) - set(new), "Existing property removed")
        for key in old.keys() | new.keys():
            if old.get(key) != new.get(key):
                require(key in allowed.get(path, set()), "Unrelated property changed")
                changes.append(path + "/" + key)
    handles = {}
    for path, props in merged.items():
        if "phandle" in props:
            value = cells(props["phandle"])
            require(len(value) == 1 and value[0] not in (0, 0xFFFFFFFF), "Invalid phandle")
            require(value[0] not in handles, "Duplicate phandle")
            handles[value[0]] = path

    def integer(path, name, expected):
        require(cells(merged[path].get(name, b"")) == [expected], "Wrong numeric property " + name)

    def text(path, name, expected):
        require(strings(merged[path].get(name, b"")) == expected, "Wrong string property " + name)

    def reference(path, name, expected):
        refs = cells(merged[path].get(name, b""))
        require([handles.get(ref) for ref in refs] == expected, "Unresolved or wrong reference " + name)

    require("/__fixups__" not in merged and "/__local_fixups__" not in merged, "Unresolved fixups")
    for path in (TWI, CPU, CARD, CODEC):
        require(enabled(merged, path), "Required device disabled")
    require(not enabled(merged, PIN_TEST), "Conflicting pinctrl test remains enabled")
    text(CODEC, "compatible", ["wlf,wm8960"])
    integer(CODEC, "reg", 0x1A)
    integer(CODEC, "#sound-dai-cells", 0)
    text(CODEC, "clock-names", ["mclk"])
    reference(CODEC, "clocks", [CLOCK])
    text(CLOCK, "compatible", ["fixed-clock"])
    integer(CLOCK, "#clock-cells", 0)
    integer(CLOCK, "clock-frequency", 12288000)
    require(not any(key.endswith("-supply") for key in merged[CODEC]), "Unverified codec supply")
    integer(TWI, "clock-frequency", 100000)
    integer(TWI, "twi_drv_used", 1)
    symbols = {key: strings(value)[0] for key, value in base["/__symbols__"].items()}
    reference(TWI, "twi-supply", [symbols["reg_dc1sw1"]])
    reference(TWI, "pinctrl-0", [symbols["twi7_pins_default"]])
    reference(TWI, "pinctrl-1", [symbols["twi7_pins_sleep"]])
    reference(CPU, "pinctrl-0", [symbols[name] for name in
                                 ["i2s0_pins_b", "i2s0_pins_c", "i2s0_pins_d", "i2s0_pins_e"]])
    reference(CPU, "pinctrl-1", [SLEEP])
    text(SLEEP, "pins", ["PB5", "PB6", "PB7", "PB8"])
    text(SLEEP, "function", ["io_disabled"])
    for name in ("tdm-num", "tx-pin"):
        integer(CPU, name, 0)
    for name, expected in [("tx-pin0-chmap", [0, 1]), ("rxfifo-pinmap", [0, 0]),
                           ("rxfifo-chmap", [0, 1])]:
        require(cells(merged[CPU].get(name, b"")) == expected, "Wrong stereo map " + name)
    require("rx-pin" not in merged[CPU], "Unused RX property")
    text(CARD, "compatible", ["allwinner,sunxi-snd-mach"])
    text(CARD, "soundcard-mach,format", ["i2s"])
    integer(CARD, "soundcard-mach,slot-num", 2)
    integer(CARD, "soundcard-mach,slot-width", 32)
    reference(CARD, "soundcard-mach,bitclock-master", [CPU_LINK])
    reference(CARD, "soundcard-mach,frame-master", [CPU_LINK])
    require(not any("inversion" in key for key in merged[CARD]), "Unexpected clock inversion")
    reference(CPU_LINK, "sound-dai", [CPU])
    reference(CODEC_LINK, "sound-dai", [CODEC])
    integer(CPU_LINK, "soundcard-mach,pll-fs", 1)
    integer(CPU_LINK, "soundcard-mach,mclk-fs", 256)
    require(cells(merged[CODEC_LINK]["soundcard-mach,pll-fp"]) == [12288000, 12288000], "Wrong codec clock")
    for key, value in [("pllin-mode", 1), ("pllin-fs", 1), ("pllout-mode", 0), ("pllout-fs", 0)]:
        integer(CODEC_LINK, "soundcard-mach," + key, value)
    text(CARD, "soundcard-mach,widgets", ["Line", "Line In", "Headphone", "Headphone Out"])
    text(CARD, "soundcard-mach,routing", ["LINPUT3", "Line In", "RINPUT3", "Line In",
                                        "Headphone Out", "HP_L", "Headphone Out", "HP_R"])
    claims = pin_claims(merged, PINS | {"PB4"})
    expected = [{"pin": pin, "owner": CPU if pin.startswith("PB") else TWI, "kind": "pinctrl-0"}
                for pin in sorted(PINS)]
    require(claims == expected, "Active pin ownership conflict")
    require(merged[CPU]["clocks"] == base[CPU]["clocks"], "CPU clock providers changed")
    return {"new_nodes": sorted(new_nodes), "changed_properties": sorted(changes),
            "active_pin_claims": claims, "unrelated_properties_preserved": True,
            "unique_phandles": len(handles), "unresolved_fixups": False}


def regressions(base, merged):
    mutations = [
        (CODEC, "reg", b"\0\0\0\x1b"),
        (CODEC, "clocks", b"\xff\xff\xff\xff"),
        (CLOCK, "clock-frequency", (12000000).to_bytes(4, "big")),
        (CODEC_LINK, "soundcard-mach,pllout-fs", b"\0\0\0\1"),
        (SLEEP, "pins", b"PB4\0PB5\0PB6\0PB7\0PB8\0"),
        (PIN_TEST, "status", b"okay\0"),
        (CARD, "soundcard-mach,routing", b"LINPUT1\0Mic Jack\0"),
        (CARD, "soundcard-mach,slot-width", (24).to_bytes(4, "big")),
        (CPU, "rxfifo-chmap", b"\0\0\0\1\0\0\0\0"),
        ("/", "unexpected-change", b"test\0"),
    ]
    for path, key, value in mutations:
        bad = copy.deepcopy(merged)
        bad[path][key] = value
        try:
            validate(base, bad)
        except ValueError:
            continue
        raise ValueError("Negative regression unexpectedly passed")
    return len(mutations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("merged", type=Path)
    parser.add_argument("--negative-checks", action="store_true")
    args = parser.parse_args()
    try:
        base_bytes = args.base.read_bytes()
        merged_bytes = args.merged.read_bytes()
        base, _ = parse(base_bytes)
        merged, _ = parse(merged_bytes)
        result = validate(base, merged)
        if args.negative_checks:
            result["negative_regressions_passed"] = regressions(base, merged)
        result["base_sha256"] = hashlib.sha256(base_bytes).hexdigest()
        result["merged_sha256"] = hashlib.sha256(merged_bytes).hexdigest()
        result["scope"] = "file-only structural check, no hardware validation"
    except (OSError, ValueError, KeyError, IndexError, struct.error) as error:
        parser.exit(1, "Overlay check failed (" + type(error).__name__ + ")\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

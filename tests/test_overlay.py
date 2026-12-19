"""File-only FDT reader checks without board files or device access."""

import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.check_overlay import cells, enabled, parse, pin_claims, strings


def fixture(body=None, names=b"compatible\0"):
    value = b"example,board\0"
    if body is None:
        body = struct.pack(">I", 1) + b"\0" * 4
        body += struct.pack(">III", 3, len(value), 0) + value
        body += b"\0" * (-len(body) % 4)
        body += struct.pack(">II", 2, 9)
    offset = 56
    name_offset = offset + len(body)
    header = struct.pack(">10I", 0xD00DFEED, name_offset + len(names),
                         offset, name_offset, 40, 17, 16, 0, len(names), len(body))
    return header + b"\0" * 16 + body + names


class OverlayTests(unittest.TestCase):
    def test_file_tree_and_cells(self):
        nodes, records = parse(fixture())
        self.assertEqual(nodes, {"/": {"compatible": b"example,board\0"}})
        self.assertEqual(records[0][:2], ("/", "compatible"))
        self.assertEqual(strings(nodes["/"]["compatible"]), ["example,board"])
        self.assertEqual(cells(struct.pack(">II", 0, 0x12345678)), [0, 0x12345678])
        with self.assertRaises(ValueError):
            cells(b"x")
        with self.assertRaises(ValueError):
            strings(b"unterminated")

    def test_truncation_and_invalid_blocks_fail(self):
        data = fixture()
        for size in range(len(data)):
            with self.subTest(size=size), self.assertRaises(ValueError):
                parse(data[:size])
        for index, value in ((0, 0), (1, 39), (2, 0), (3, 0), (5, 16),
                             (8, len(data)), (9, len(data))):
            bad = bytearray(data)
            struct.pack_into(">I", bad, index * 4, value)
            with self.subTest(index=index), self.assertRaises(ValueError):
                parse(bad)
        for body in (struct.pack(">II", 2, 9),
                     struct.pack(">I", 1) + b"\0" * 4 + struct.pack(">I", 9),
                     struct.pack(">III", 3, 100, 0)):
            with self.assertRaises(ValueError):
                parse(fixture(body))

    def test_duplicate_property_and_invalid_name_fail(self):
        data = fixture()
        body = data[56:struct.unpack_from(">I", data, 12)[0]]
        prop = body[8:-8]
        for changed in (body[:-8] + prop + body[-8:],
                        body.replace(b"\0\0\0\0", b"bad\0", 1)):
            with self.assertRaises(ValueError):
                parse(fixture(changed))

    def test_pin_claims_respect_disabled_ancestors_and_gpio_hogs(self):
        number = lambda value: struct.pack(">I", value)
        tree = {
            "/": {},
            "/pinctrl@0": {"phandle": number(1), "#gpio-cells": number(3)},
            "/pinctrl@0/pins": {"phandle": number(2), "pins": b"PB5\0PB6\0"},
            "/pinctrl@0/hog": {"gpio-hog": b"", "gpios": struct.pack(">III", 1, 5, 0)},
            "/audio": {"pinctrl-0": number(2)},
            "/disabled": {"status": b"disabled\0"},
            "/disabled/child": {"pinctrl-0": number(2)},
        }
        self.assertFalse(enabled(tree, "/disabled/child"))
        claims = pin_claims(tree, {"PB5", "PB6"})
        self.assertEqual([(item["pin"], item["owner"]) for item in claims],
                         [("PB5", "/audio"), ("PB5", "/pinctrl@0/hog"), ("PB6", "/audio")])

    def test_cli_rejects_wrong_board_without_modifying_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "test.dtb"
            data = fixture()
            path.write_bytes(data)
            process = subprocess.run([sys.executable, "-B", "tools/check_overlay.py",
                                      str(path), str(path)], capture_output=True, timeout=5)
            self.assertEqual(process.returncode, 1)
            self.assertEqual(process.stdout, b"")
            self.assertIn(b"Overlay check failed", process.stderr)
            self.assertEqual(path.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()

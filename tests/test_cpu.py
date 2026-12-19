"""CPU identification and reversible current-thread selection."""

import os
import unittest
from unittest.mock import patch

from encodaurex.cpu import a76_candidates, selected_cpu
from encodaurex.modem import ModemError


class CpuTests(unittest.TestCase):
    def test_require_exact_arm_part_and_allowed_cpu(self):
        source = "\n\n".join(
            f"processor : {cpu}\nCPU implementer : {vendor}\nCPU part : {part}"
            for cpu, vendor, part in ((0, "0x41", "0xd05"), (6, "0x41", "0xd0b"),
                                      (7, "0x41", "0xd0b"), (8, "0x99", "0xd0b")))
        self.assertEqual(a76_candidates(source, {0, 7, 8}), [7])
        self.assertEqual(a76_candidates(source, {0}), [])
        self.assertEqual(a76_candidates("processor : bad\nCPU part : 0xd0b", {0}), [])

    @unittest.skipUnless(hasattr(os, "sched_getaffinity"), "Linux affinity unavailable")
    def test_restore_after_success_and_error(self):
        original = os.sched_getaffinity(0)
        cpu = min(original)
        for fail in (False, True):
            try:
                with selected_cpu(cpu):
                    self.assertEqual(os.sched_getaffinity(0), {cpu})
                    if fail:
                        raise RuntimeError("synthetic inference failure")
            except RuntimeError:
                self.assertTrue(fail)
            self.assertEqual(os.sched_getaffinity(0), original)
        with patch("encodaurex.cpu.os.sched_setaffinity") as setter:
            with self.assertRaises(ModemError), selected_cpu(max(original) + 1):
                pass
            setter.assert_not_called()
            with selected_cpu(None):
                pass
            setter.assert_not_called()


if __name__ == "__main__":
    unittest.main()

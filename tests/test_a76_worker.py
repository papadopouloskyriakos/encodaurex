"""Offline affinity checks without changing the test process or its parent."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from tools import a76_worker


class A76WorkerTests(unittest.TestCase):
    def exercise(self, mode='success'):
        original = {0, 1, 6} if mode == 'missing-core' else set(range(8))
        worker = set(original)
        parent = {6, 7} if mode == 'restricted-guard' else set(range(8))
        changes = []
        calls = []
        cpuinfo = '\n\n'.join(
            f'processor : {cpu}\nCPU implementer : 0x41\nCPU part : {part}\n'
            for cpu, part in ((6, '0xd0b'), (7, '0xd05' if mode == 'wrong-core' else '0xd0b')))

        def get_mask(pid):
            if pid == 0:
                return set(worker)
            self.assertEqual(pid, 123)
            if mode == 'changed-guard' and changes:
                return {6, 7}
            return set(parent)

        def set_mask(pid, mask):
            nonlocal worker
            self.assertEqual(pid, 0)
            changes.append(set(mask))
            if mode != 'failed-readback' or mask != {6, 7}:
                worker = set(mask)

        def run_module(name, run_name):
            self.assertEqual(name, 'encodaurex.hybrid')
            self.assertEqual(run_name, '__main__')
            self.assertEqual(worker, {6, 7})
            self.assertEqual(parent, set(range(8)))
            calls.append(name)
            if mode == 'worker-failure':
                raise ValueError('worker failed')

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(a76_worker.os, 'getppid', return_value=123), \
                patch.object(a76_worker.os, 'sched_getaffinity', side_effect=get_mask, create=True), \
                patch.object(a76_worker.os, 'sched_setaffinity', side_effect=set_mask, create=True), \
                patch.object(a76_worker.Path, 'read_text', return_value=cpuinfo), \
                patch.object(a76_worker, 'current_cpu', return_value=6), \
                patch.object(a76_worker.runpy, 'run_module', side_effect=run_module), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            if mode == 'success':
                a76_worker.main()
            elif mode == 'worker-failure':
                with self.assertRaisesRegex(ValueError, 'worker failed'):
                    a76_worker.main()
            else:
                with self.assertRaises(RuntimeError):
                    a76_worker.main()
        self.assertEqual(worker, original)
        self.assertEqual(stdout.getvalue(), '')
        records = [json.loads(line) for line in stderr.getvalue().splitlines()]
        admitted = mode in ('success', 'worker-failure')
        self.assertEqual(len(calls), int(admitted))
        if admitted:
            self.assertEqual(records[0]['allowed_cpus'], [6, 7])
            self.assertEqual(records[0]['guard_allowed_cpus'], list(range(8)))
        if changes:
            self.assertEqual(changes, [{6, 7}, original])
            self.assertTrue(records[-1]['restored'])
        else:
            self.assertEqual(records, [])

    def test_worker_mask_and_unrestricted_guard(self):
        self.exercise()

    def test_worker_failure_restores_mask(self):
        self.exercise('worker-failure')

    def test_rejects_wrong_core_type(self):
        self.exercise('wrong-core')

    def test_rejects_unavailable_core(self):
        self.exercise('missing-core')

    def test_rejects_restricted_guard(self):
        self.exercise('restricted-guard')

    def test_failed_worker_readback_restores_mask(self):
        self.exercise('failed-readback')

    def test_changed_guard_readback_restores_worker(self):
        self.exercise('changed-guard')


if __name__ == '__main__':
    unittest.main()

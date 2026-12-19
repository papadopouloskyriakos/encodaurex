"""Exercise thermal failure and process-group cleanup without neural work."""

import argparse
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("inference_guard", Path(__file__).parents[1] / "tools/benchmark_inference.py")
GUARD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GUARD)


class GuardTests(unittest.TestCase):
    def test_sensor_preflight_before_process(self):
        with patch.object(GUARD, "temperatures", side_effect=OSError("sensor unavailable")), \
                patch.object(GUARD.subprocess, "Popen") as launch:
            with self.assertRaises(OSError):
                GUARD.guarded(argparse.Namespace())
            launch.assert_not_called()

    def test_sensor_failure_and_parent_signal_reap_descendants(self):
        actual_popen = subprocess.Popen
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / "plan.json").write_text('[{"name":"unused"}]')
                args = argparse.Namespace(output=root / "result", plan=root / "plan.json",
                                          model=root / "model", threads=1, start=62, stop=70, a76=False)
                processes = []
                pidfile = root / "pids.json"
                code = ("import subprocess,sys,time,os,json,pathlib; "
                        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(20)']); "
                        f"pathlib.Path({str(pidfile)!r}).write_text(json.dumps([os.getpid(),p.pid])); "
                        "time.sleep(20)")

                def launch(*unused, **kwargs):
                    process = actual_popen([sys.executable, "-c", code], **kwargs)
                    processes.append(process)
                    deadline = time.monotonic() + 3
                    while not pidfile.exists():
                        if time.monotonic() > deadline:
                            raise AssertionError("test worker did not start")
                        time.sleep(.01)
                    return process

                calls = 0

                def sensors():
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        return [61]
                    if interrupted and calls == 2:
                        os.kill(os.getpid(), signal.SIGTERM)
                    raise OSError("simulated sensor loss")

                with patch.object(GUARD.subprocess, "Popen", side_effect=launch), \
                        patch.object(GUARD, "temperatures", side_effect=sensors):
                    self.assertEqual(GUARD.guarded(args), 1)
                self.assertIsNotNone(processes[0].poll())
                for pid in json.loads(pidfile.read_text()):
                    state = Path(f"/proc/{pid}/stat")
                    if state.exists():
                        self.assertEqual(state.read_text().split()[2], "Z")
                result = json.loads((args.output / "results.json").read_text())
                self.assertEqual(result["state"], "STOPPED")


if __name__ == "__main__":
    unittest.main()

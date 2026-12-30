"""Lookahead may submit work ahead of a slow block, but must publish in order."""
from concurrent.futures import Future
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from stream import Releases


class ReleaseOrderTests(TestCase):
    def test_slow_block_and_interrupted_next_block(self):
        class Pool:
            def __init__(self):
                self.calls = []

            def submit(self, fn, job, method, seed):
                result = Future()
                self.calls.append(result)
                return result

        pool = Pool()
        with TemporaryDirectory() as tmp:
            release = Releases(Path(tmp), None, 42, None)
            with patch.object(release, 'repair') as repair:
                release.block(pool, [0, 1], 0)
                self.assertEqual(len(pool.calls), 2)
                def next_jobs():
                    yield 2
                    self.assertEqual(len(pool.calls), 3)
                    repair.assert_not_called()
                    for future in pool.calls:
                        future.set_result(({}, 0.))
                    raise EOFError
                with self.assertRaises(EOFError):
                    release.block(pool, next_jobs(), 2)
                release.flush()
                repair.assert_called_once_with(pool, [0, 1], {0:{}, 1:{}}, 0)

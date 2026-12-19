"""Partition provenance, single-cut graph boundaries and real CPU proxy checks."""

import copy
import hashlib
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

from encodaurex.accelerator import BOUNDARIES, CONTRACT, read_candidate
from encodaurex.codec import WEIGHT_SHA256
from encodaurex.modem import ModemError


class CandidateTests(unittest.TestCase):
    def test_hash_shape_source_and_file_set(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            raw = b"source graph"
            blobs = {"network.nb": b"VPMN" + struct.pack("<II", 0x20000, 0x1000003B),
                     "remainder.onnx": b"remainder"}
            meta = dict(contract=CONTRACT, stage="stage2", checkpoint_sha256=WEIGHT_SHA256,
                        source_sha256=hashlib.sha256(raw).hexdigest(), input_shape=[1, 512, 1, 150],
                        output_shape=BOUNDARIES["stage2"], interface_dtype="float16", target="0x1000003b",
                        files={k: dict(bytes=len(v), sha256=hashlib.sha256(v).hexdigest())
                               for k, v in blobs.items()})
            for name, value in blobs.items():
                (root / name).write_bytes(value)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(meta))
            self.assertEqual(read_candidate(root, raw)[1], blobs)
            fixed = dict(meta, stage="full", output_shape=BOUNDARIES["full"],
                         interface_dtype="float16-to-dfp13", output_fractional_bits=13,
                         files={"network.nb": meta["files"]["network.nb"]})
            manifest.write_text(json.dumps(fixed))
            self.assertEqual(read_candidate(root, raw)[0]["output_fractional_bits"], 13)
            for bad in (12, None, True, 13.0):
                manifest.write_text(json.dumps(dict(fixed, output_fractional_bits=bad)))
                with self.assertRaises(ModemError):
                    read_candidate(root, raw)
            manifest.write_text(json.dumps(meta))
            with self.assertRaises(ModemError):
                read_candidate(root, b"other graph")
            for field, value in (("stage", "stage4"), ("target", "0x10000020"),
                                 ("interface_dtype", "int8"), ("output_shape", [1, 2, 1, 48000]),
                                 ("input_shape", [1, 512, 150]), ("checkpoint_sha256", "bad")):
                bad = dict(meta, **{field: value})
                manifest.write_text(json.dumps(bad))
                with self.assertRaises(ModemError):
                    read_candidate(root, raw)
            for size in (True, 0, 100_000_001, 12.5):
                bad = copy.deepcopy(meta)
                bad["files"]["network.nb"]["bytes"] = size
                manifest.write_text(json.dumps(bad))
                with self.assertRaises(ModemError):
                    read_candidate(root, raw)
            bad = copy.deepcopy(meta)
            bad["files"]["../escape"] = bad["files"].pop("network.nb")
            manifest.write_text(json.dumps(bad))
            with self.assertRaises(ModemError):
                read_candidate(root, raw)
            for invalid in ('{"stage":"stage2","stage":"stage3"}', " " * 16385, "[]"):
                manifest.write_text(invalid)
                with self.assertRaises(ModemError):
                    read_candidate(root, raw)
            manifest.write_text(json.dumps(meta))
            (root / "network.nb").write_bytes(b"corrupt")
            with self.assertRaises(ModemError):
                read_candidate(root, raw)


@unittest.skipUnless(os.environ.get("ENCODAUREX_TEST_SPLIT") and os.environ.get("ENCODAUREX_TEST_ONNX"),
                     "optional real graphs not selected")
class PartitionTests(unittest.TestCase):
    def test_dfp13_adapter_scales_signed_values_and_keeps_tail(self):
        import numpy as np
        from encodaurex.hybrid import HybridDecoder
        from encodaurex.inference import Segment
        from tools.npu_graph import export
        split = Path(os.environ["ENCODAUREX_TEST_SPLIT"])
        fallback = Path(os.environ["ENCODAUREX_TEST_ONNX"])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            nbg = root / "test.nb"
            nbg.write_bytes(b"VPMN" + struct.pack("<II", 0x20000, 0x1000003B))
            bundle = root / "fixed"
            export(split, "full", bundle, nbg, True)
            decoder = HybridDecoder(split, fallback, bundle)
            integers = np.tile(np.array([-32768, -1, 0, 32767], "<i2"), 24000).reshape(2, 48000)
            class Proxy:
                observation = {"CPU_test_proxy": True}
                def run(self, data):
                    return integers.tobytes()
            decoder.network = Proxy()
            for books in (2, 4):
                segment = Segment(0, 150, .125, bytes(books * 150 * 10 // 8))
                np.testing.assert_array_equal(decoder.decode(segment, books), integers.astype(np.float32) / 8192 * .125)
                tail = Segment(0, 2, .125, bytes((books * 2 * 10 + 7) // 8))
                np.testing.assert_array_equal(decoder.decode(tail, books), decoder.fallback.decode(tail, books))
            with self.assertRaises(ValueError):
                export(split, "stage3", root / "bad", nbg, True)

    def test_exact_live_boundary_and_native_normalization(self):
        import numpy as np
        import onnx
        from onnx import numpy_helper
        from encodaurex.npu import read_split, session
        from tools.compile_npu import static_graph
        from tools.npu_graph import partition, fuse_normalization, STAGES
        model = static_graph(read_split(Path(os.environ["ENCODAUREX_TEST_SPLIT"]))["back.onnx"])
        source = np.sin(np.arange(512 * 150, dtype=np.float32) * .017).reshape(1, 512, 1, 150)
        expected = session(model.SerializeToString()).run(None, {"features": source})[0]
        for stage, boundary in STAGES.items():
            prefix, rest = partition(model, boundary)
            before, after = session(prefix.SerializeToString()), session(rest.SerializeToString())
            feature = before.run(None, {"features": source})[0]
            self.assertEqual(list(feature.shape), BOUNDARIES[stage])
            actual = after.run(None, {boundary: feature})[0]
            np.testing.assert_allclose(actual, expected, atol=1e-5, rtol=1e-4)
            fused, count = fuse_normalization(prefix)
            self.assertEqual(count, 8 if stage == "stage2" else 12)
            tensors = {v.name: numpy_helper.to_array(v) for v in fused.graph.initializer}
            for node in fused.graph.node:
                if node.op_type == "EAGroupNorm":
                    self.assertEqual(tensors[node.input[1]].ndim, 1)
                    self.assertEqual(tensors[node.input[1]].shape, tensors[node.input[2]].shape)
            broken = copy.deepcopy(prefix)
            norm = next(n for n in broken.graph.node if n.op_type == "InstanceNormalization")
            tensor = next(v for v in broken.graph.initializer if v.name == norm.input[1])
            tensor.CopyFrom(numpy_helper.from_array(np.array([2], np.float32), tensor.name))
            with self.assertRaisesRegex(ValueError, "fusion contract"):
                fuse_normalization(broken)
        with self.assertRaises(ValueError):
            partition(model, "unknown")
        with self.assertRaises(ValueError):
            partition(model, model.graph.output[0].name)
        branching = copy.deepcopy(model)
        first = branching.graph.node[0].output[0]
        branching.graph.node[-1].input.append(first)
        with self.assertRaisesRegex(ValueError, "additional live"):
            partition(branching, STAGES["stage3"])
        branching.graph.node[-1].input[-1] = model.graph.input[0].name
        with self.assertRaisesRegex(ValueError, "additional live"):
            partition(branching, STAGES["stage3"])

    def test_partition_adapter_and_invalid_outputs(self):
        import numpy as np
        from encodaurex.hybrid import HybridDecoder
        from encodaurex.inference import Segment
        from encodaurex.npu import read_split, session
        from tools.compile_npu import static_graph
        from tools.npu_graph import export, partition, STAGES
        split = Path(os.environ["ENCODAUREX_TEST_SPLIT"])
        fallback = Path(os.environ["ENCODAUREX_TEST_ONNX"])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            nbg = root / "test.nb"
            nbg.write_bytes(b"VPMN" + struct.pack("<II", 0x20000, 0x1000003B))
            for stage in STAGES:
                bundle = root / stage
                export(split, stage, bundle, nbg)
                decoder = HybridDecoder(split, fallback, bundle)
                front, _ = partition(static_graph(read_split(split)["back.onnx"]), STAGES[stage])
                cpu = session(front.SerializeToString())
                class Proxy:
                    observation = {"CPU_test_proxy": True}
                    def run(self, data):
                        values = np.frombuffer(data, "<f2").astype(np.float32).reshape(1, 512, 1, 150)
                        return cpu.run(None, {"features": values})[0].astype("<f2").tobytes()
                decoder.network = Proxy()
                for books in (2, 4):
                    segment = Segment(0, 150, .1, bytes(books * 150 * 10 // 8))
                    actual = decoder.decode(segment, books)
                    reference = decoder.fallback.decode(segment, books)
                    self.assertLess(float(np.max(np.abs(actual - reference))), .001)
                    self.assertIn("remainder_seconds", decoder.observation)
                with self.assertRaises(FileExistsError):
                    export(split, stage, bundle, nbg)
                decoder.network.run = lambda data: b"short"
                with self.assertRaisesRegex(ModemError, "output size"):
                    decoder.decode(segment, books)


if __name__ == "__main__":
    unittest.main()

"""Static split integrity, exact normalization extents and optional real parity."""

import copy
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from encodaurex.codec import WEIGHT_SHA256
from encodaurex.modem import ModemError
from encodaurex.npu import CONTRACT, ProxyDecoder, decode, normalization_grid, padded_grid, read_split


class ArtifactTests(unittest.TestCase):
    def test_nbg_rejects_wrong_target_and_short_header(self):
        from tools.compile_npu import nbg_header
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "candidate.nb"
            for value in (b"", b"bad", b"VPMN" + struct.pack("<II", 0x1001e, 0x10000020)):
                path.write_bytes(value)
                with self.assertRaises(ValueError):
                    nbg_header(path)
            path.write_bytes(b"VPMN" + struct.pack("<II", 0x20000, 0x1000003B))
            result = nbg_header(path)
            self.assertEqual(result["target"], "0x1000003b")
            self.assertIn("header check only", result["scope"])

    def test_normalization_keeps_uncropped_population(self):
        for channels, length in ((256, 1208), (128, 6005), (64, 24004),
                                  (32, 48002), (64, 24000), (32, 24000)):
            height, width = normalization_grid(channels * length)
            self.assertEqual(height * width, channels * length)
            self.assertLessEqual(height, width)
        self.assertEqual(normalization_grid(32 * 48002), (64, 24001))
        self.assertEqual(padded_grid(32 * 48002), (1501, 1024, 960))
        self.assertEqual(64 * (24001 + 15), 1501 * 1024)
        for bad in (0, -1, True, 2.5, 2_000_001):
            with self.assertRaises(ModemError):
                normalization_grid(bad)

    def test_padding_corrects_mean_and_centered_variance(self):
        import math
        values = [10.0 + math.sin(i * .31) for i in range(317)]
        height, width, extra = padded_grid(len(values))

        def mean(items):
            padded = items + [0.0] * extra
            rows = [sum(padded[i:i + width]) / width for i in range(0, len(padded), width)]
            return sum(rows) / height * ((len(values) + extra) / len(values))

        center = mean(values)
        self.assertAlmostEqual(center, sum(values) / len(values), places=12)
        variance = mean([(x - center) ** 2 for x in values])
        expected = sum(x * x for x in values) / len(values) - center * center
        self.assertAlmostEqual(variance, expected, places=11)

    def test_manifest_and_exact_bytes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            expected = {"front.onnx": b"front bytes", "back.onnx": b"back bytes"}
            meta = dict(contract=CONTRACT, checkpoint_sha256=WEIGHT_SHA256, tokens=150,
                        input_shape=[1, 512, 1, 150], output_shape=[1, 2, 1, 48000],
                        files={name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                               for name, data in expected.items()})
            for name, data in expected.items():
                (root / name).write_bytes(data)
            manifest = root / "manifest.json"
            manifest.write_text(json.dumps(meta))
            verified = read_split(root)
            self.assertEqual(verified, expected)
            (root / "front.onnx").write_bytes(b"changed after read")
            self.assertEqual(verified["front.onnx"], expected["front.onnx"])
            with self.assertRaises(ModemError):
                read_split(root)
            (root / "front.onnx").write_bytes(expected["front.onnx"])
            variants = []
            for field, value in (("tokens", 149), ("checkpoint_sha256", "bad"),
                                 ("input_shape", [1, 512, 150])):
                bad = copy.deepcopy(meta)
                bad[field] = value
                variants.append(json.dumps(bad))
            for size in (True, 0, 100_000_001, 1.5):
                bad = copy.deepcopy(meta)
                bad["files"]["back.onnx"]["bytes"] = size
                variants.append(json.dumps(bad))
            variants += ['{"tokens":150,"tokens":150}', "[", " " * 16385]
            for data in variants:
                manifest.write_text(data)
                with self.assertRaises(ModemError):
                    read_split(root)

    def test_no_overwrite_before_loading(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "keep.wav"
            path.write_bytes(b"keep")
            with self.assertRaises(FileExistsError):
                decode(Path("missing"), path, Path("missing"), Path("missing"))
            self.assertEqual(path.read_bytes(), b"keep")


@unittest.skipUnless(os.environ.get("ENCODAUREX_TEST_SPLIT") and
                     os.environ.get("ENCODAUREX_TEST_ONNX"), "optional static split not selected")
class SplitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.model_dir = Path(os.environ["ENCODAUREX_TEST_SPLIT"])
        cls.fallback = Path(os.environ["ENCODAUREX_TEST_ONNX"])
        cls.decoder = ProxyDecoder(cls.model_dir, cls.fallback)

    def test_runtime_receives_verified_bytes_and_checks_interface(self):
        from types import SimpleNamespace
        graphs = read_split(self.model_dir)
        with patch("encodaurex.npu.session", side_effect=[self.decoder.front, self.decoder.back]) as load:
            ProxyDecoder(self.model_dir, self.fallback)
            self.assertEqual([x.args[0] for x in load.call_args_list], list(graphs.values()))
        with patch.object(self.decoder.back, "get_outputs", return_value=[
                SimpleNamespace(name="audio", type="tensor(float)", shape=[1, 2, 1, 47999])]), \
                patch("encodaurex.npu.session", side_effect=[self.decoder.front, self.decoder.back]):
            with self.assertRaises(ModemError):
                ProxyDecoder(self.model_dir, self.fallback)

    def test_lowering_rejects_external_data_and_wrong_geometry(self):
        import onnx
        from onnx import TensorProto, helper
        from tools.compile_npu import lower, static_graph
        shape = [1, 512, 1, 150]
        graph = helper.make_graph([helper.make_node("Elu", ["features"], ["out"], alpha=.5)],
                                  "negative", [helper.make_tensor_value_info("features", TensorProto.FLOAT, shape)],
                                  [helper.make_tensor_value_info("out", TensorProto.FLOAT, shape)])
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=9)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "input.onnx"
            output = Path(temporary) / "candidate"
            path.write_bytes(model.SerializeToString())
            with self.assertRaisesRegex(ValueError, "unit ELU"):
                lower(path, output, prefix="out")
            self.assertFalse(output.exists())
            with self.assertRaisesRegex(ValueError, "unknown contiguous"):
                lower(path, output, prefix="missing")
            model.graph.input[0].type.tensor_type.shape.dim[-1].dim_value = 149
            model.graph.output[0].type.tensor_type.shape.dim[-1].dim_value = 149
            path.write_bytes(model.SerializeToString())
            with self.assertRaisesRegex(ValueError, "static EnCodec suffix"):
                lower(path, output, prefix="out")
        tensor = helper.make_tensor("external", TensorProto.FLOAT, [1], [1.0])
        tensor.data_location = TensorProto.EXTERNAL
        tensor.external_data.add(key="location", value="not-read.bin")
        model.graph.initializer.append(tensor)
        with self.assertRaisesRegex(ValueError, "external tensor"):
            static_graph(model.SerializeToString())

    @unittest.skipUnless(shutil.which("g++"), "optional compiler not available")
    def test_generated_writer_does_not_clobber(self):
        from tools.compile_npu import CPP_SAVE
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "save.cc"
            source.write_text('#include <stdexcept>\n#include <cstddef>\n' + CPP_SAVE + '''
int main(int argc, char** argv) {
  try { save_exclusive(argv[1], "new", 3); return 0; }
  catch (...) { return 1; }
}
''')
            executable = root / "save"
            subprocess.run(["g++", "-std=c++14", str(source), "-o", str(executable)],
                           capture_output=True, check=True, timeout=30)
            output = root / "output"
            self.assertEqual(subprocess.run([str(executable), str(output)]).returncode, 0)
            self.assertEqual(output.read_bytes(), b"new")
            output.write_bytes(b"keep")
            self.assertEqual(subprocess.run([str(executable), str(output)]).returncode, 1)
            self.assertEqual(output.read_bytes(), b"keep")

    def test_cli_no_training_stack_and_atomic_failure(self):
        from test_inference import container
        import wave
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input.ecdc"
            source.write_bytes(container(48001, 4))
            output = root / "result.wav"
            command = [sys.executable, "-B", "-c",
                       "import sys; sys.modules['torch']=None; sys.modules['encodec']=None; "
                       "from encodaurex.npu import main; main()", "proxy", str(source), str(output),
                       "--model", str(self.model_dir), "--fallback", str(self.fallback)]
            result = subprocess.run(command, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["execution"], "CPU proxy only")
            with wave.open(str(output), "rb") as reader:
                self.assertEqual(reader.getnframes(), 48001)
            before = output.read_bytes()
            again = subprocess.run(command, capture_output=True)
            self.assertEqual(again.returncode, 1)
            self.assertNotIn(b"Traceback", again.stderr)
            self.assertEqual(output.read_bytes(), before)
            output.unlink()
            source.write_bytes(source.read_bytes() + b"bad trailer")
            with self.assertRaises(ModemError):
                decode(source, output, self.model_dir, self.fallback)
            self.assertFalse(output.exists())
            self.assertFalse(list(root.glob(".result.wav.*")))

    @unittest.skipUnless(os.environ.get("ENCODAUREX_TEST_WEIGHTS"), "optional reference not selected")
    def test_real_varied_tails_and_reference_overlap(self):
        from test_inference import InferenceTests
        report = os.environ.get("ENCODAUREX_SPLIT_PARITY_REPORT")
        environment = dict(os.environ)
        environment.pop("ENCODAUREX_PARITY_REPORT", None)
        if report:
            environment["ENCODAUREX_PARITY_REPORT"] = report
        with patch.dict(os.environ, environment, clear=True):
            InferenceTests.test_real_varied_tails_and_reference_overlap(self)


if __name__ == "__main__":
    unittest.main()

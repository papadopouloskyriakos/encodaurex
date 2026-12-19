"""Validate opt-in experimental NPU partitions without importing a runtime."""

import hashlib
import json
from pathlib import Path

from .codec import WEIGHT_SHA256
from .inference import _unique_pairs
from .modem import ModemError
from .viplite import check_nbg

CONTRACT = "encodaurex-npu-partition-v1"
BOUNDARIES = {"full": [1, 2, 1, 48000], "stage2": [1, 128, 1, 6000],
              "stage3": [1, 64, 1, 24000]}


def read_candidate(directory: Path, source_graph: bytes):
    """A manifest records provenance, not a signature. Use trusted local exports."""
    try:
        with (directory / "manifest.json").open("rb") as source:
            data = source.read(16385)
        if len(data) > 16384:
            raise ValueError("oversized manifest")
        meta = json.loads(data, object_pairs_hook=_unique_pairs)
        stage = meta["stage"]
        interface = meta["interface_dtype"]
        if interface == "float16-to-dfp13":
            if stage != "full" or type(meta.get("output_fractional_bits")) is not int or meta["output_fractional_bits"] != 13:
                raise ValueError("unsupported fixed-point boundary")
        elif interface != "float16" or "output_fractional_bits" in meta:
            raise ValueError("unsupported partition precision")
        if (meta["contract"] != CONTRACT or meta["checkpoint_sha256"] != WEIGHT_SHA256
                or meta["source_sha256"] != hashlib.sha256(source_graph).hexdigest()
                or stage not in BOUNDARIES or meta["output_shape"] != BOUNDARIES[stage]
                or meta["input_shape"] != [1, 512, 1, 150]
                or meta["target"] != "0x1000003b"):
            raise ValueError("partition contract mismatch")
        expected = {"network.nb"} if stage == "full" else {"network.nb", "remainder.onnx"}
        if set(meta["files"]) != expected:
            raise ValueError("unexpected partition files")
        blobs = {}
        for name in sorted(expected):
            item = meta["files"][name]
            if type(item["bytes"]) is not int or not 1 <= item["bytes"] <= 100_000_000:
                raise ValueError("invalid partition file size")
            with (directory / name).open("rb") as source:
                raw = source.read(item["bytes"] + 1)
            if len(raw) != item["bytes"] or hashlib.sha256(raw).hexdigest() != item["sha256"]:
                raise ValueError("partition artifact mismatch")
            blobs[name] = raw
        check_nbg(blobs["network.nb"])
        return meta, blobs
    except (OSError, ValueError, KeyError, TypeError, UnicodeError, RecursionError) as error:
        raise ModemError("invalid NPU partition artifact") from error

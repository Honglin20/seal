"""Run from an installed experiment wheel, outside the business source tree."""

from __future__ import annotations

import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import platform
import shutil
from pathlib import Path

import torch
from seal_cage_experiment import cage_core, experiment
from seal_cage_experiment._seal import close, flush


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["verify", "run"])
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--samples", type=int, default=2)
    args = parser.parse_args()
    torch.set_num_threads(1)
    torch.use_deterministic_algorithms(True)
    module = Path(cage_core.__file__).resolve()
    if not any(str(module).endswith(suffix) for suffix in importlib.machinery.EXTENSION_SUFFIXES):
        raise AssertionError("CAGE must be loaded from a native extension")
    assert "site-packages" in module.parts
    output = {
        "pid": os.getpid(),
        "python": platform.python_version(),
        "torch": torch.__version__,
        "native_module": str(module),
        "native_sha256": hashlib.sha256(module.read_bytes()).hexdigest(),
        "compiler_on_path": shutil.which("gcc") is not None,
    }
    if args.mode == "verify":
        assert os.environ.get("SEAL_TELEMETRY") == "off"
        assert args.reference is not None
        spec = importlib.util.spec_from_file_location("original_cage", args.reference)
        original = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(original)
        differences = []
        for seed in (11, 12):
            initial, data = experiment.fixture(seed)
            compiled, stats = experiment.train(
                initial,
                data,
                steps=40,
                learning_rate=0.03,
                cage_class=cage_core.CAGE,
                tracked=False,
            )
            reference, reference_stats = experiment.train(
                initial, data, steps=40, learning_rate=0.03, cage_class=original.CAGE, tracked=False
            )
            difference = max(
                float((a.detach() - b.detach()).abs().max())
                for a, b in zip(compiled.parameters(), reference.parameters())
            )
            assert all(
                torch.equal(a, b) for a, b in zip(compiled.parameters(), reference.parameters())
            )
            assert stats == reference_stats
            assert stats["corrected_parameters"] > 0 and stats["max_correction"] > 0
            differences.append({"seed": seed, "max_abs_difference": difference, **stats})
        output["equivalence"] = differences
    else:
        assert args.samples > 0
        output["reports"] = [
            {"seed": 11 + index, **experiment.evaluate(seed=11 + index)}
            for index in range(args.samples)
        ]
        output["flushed"] = flush(timeout=15)
        output["closed"] = close(timeout=5)
        assert output["flushed"] and output["closed"]
    args.output.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(output))


if __name__ == "__main__":
    main()

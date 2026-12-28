"""aggregate_benchmark must accept null eval_ids and a mix of numbers and strings."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "skill-creator" / "scripts" / "aggregate_benchmark.py"


def _evals_run(benchmark_dir: Path) -> list:
    spec = importlib.util.spec_from_file_location("aggregate_benchmark", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.generate_benchmark(benchmark_dir)["metadata"]["evals_run"]


@pytest.mark.parametrize(
    ("eval_ids", "expected"),
    [
        ([0, None], [0, 1]),  # null falls back to the directory's position
        (["login", None, 10, 2], [1, 2, 10, "login"]),
    ],
)
def test_evals_run_with_null_and_mixed_ids(tmp_path: Path, eval_ids: list, expected: list) -> None:
    for i, eval_id in enumerate(eval_ids):
        run = tmp_path / f"eval-{i}" / "with_skill" / "run-1"
        run.mkdir(parents=True)
        (run / "grading.json").write_text("{}", encoding="utf-8")
        (tmp_path / f"eval-{i}" / "eval_metadata.json").write_text(json.dumps({"eval_id": eval_id}), encoding="utf-8")

    assert _evals_run(tmp_path) == expected

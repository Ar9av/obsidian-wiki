"""generate_review.find_runs must order runs when some have no eval_id.

build_run sets "eval_id": None for a run without eval_metadata.json (or
without the key in it). Comparing that None with another run's number raised
TypeError, so one such directory kept the whole viewer from opening.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "skill-creator" / "eval-viewer" / "generate_review.py"


def _find_runs(workspace: Path) -> list[dict]:
    spec = importlib.util.spec_from_file_location("generate_review", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.find_runs(workspace)


def _make_run(workspace: Path, name: str, metadata: dict | None) -> None:
    (workspace / name / "outputs").mkdir(parents=True)
    if metadata is not None:
        (workspace / name / "eval_metadata.json").write_text(json.dumps(metadata), encoding="utf-8")


def test_runs_without_eval_id_sort_after_numbered_ones(tmp_path: Path) -> None:
    _make_run(tmp_path, "a-no-metadata", None)
    _make_run(tmp_path, "b-second", {"eval_id": 1, "prompt": "b"})
    _make_run(tmp_path, "c-no-key", {"prompt": "c"})
    _make_run(tmp_path, "d-first", {"eval_id": 0, "prompt": "d"})

    assert [r["id"] for r in _find_runs(tmp_path)] == ["d-first", "b-second", "a-no-metadata", "c-no-key"]


def test_runs_with_string_eval_ids_keep_their_order(tmp_path: Path) -> None:
    _make_run(tmp_path, "a-named", {"eval_id": "b"})
    _make_run(tmp_path, "b-empty", {"eval_id": ""})

    assert [r["id"] for r in _find_runs(tmp_path)] == ["b-empty", "a-named"]


def test_runs_with_mixed_eval_id_types_sort_numbers_then_strings_then_missing(tmp_path: Path) -> None:
    _make_run(tmp_path, "a-no-metadata", None)
    _make_run(tmp_path, "b-named", {"eval_id": "login"})
    _make_run(tmp_path, "c-ten", {"eval_id": 10})
    _make_run(tmp_path, "d-two", {"eval_id": 2})

    assert [r["id"] for r in _find_runs(tmp_path)] == ["d-two", "c-ten", "b-named", "a-no-metadata"]

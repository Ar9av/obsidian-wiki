"""generate_report.py must accept a history entry whose test_results is null.

run_loop.py writes ``"test_results": null`` (with the other test_* keys null)
for every iteration when no holdout set is used, e.g. ``--holdout 0``, and
passes that history straight to generate_html. dict.get(key, default) does not
replace an explicit null, so the report crashed with
``TypeError: 'NoneType' object is not iterable``.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "skills" / "skill-creator" / "scripts" / "generate_report.py"


def _load():
    spec = importlib.util.spec_from_file_location("skill_creator_generate_report", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_null_test_results_renders_a_train_only_report() -> None:
    row = {"query": "make a chart", "should_trigger": True, "pass": True, "triggers": 1, "runs": 1}
    data = {
        "holdout": 0,
        "history": [
            {
                "iteration": 1,
                "description": "d",
                "train_passed": 1,
                "train_total": 1,
                "train_results": [row],
                "test_passed": None,
                "test_failed": None,
                "test_total": None,
                "test_results": None,
            }
        ],
    }
    html = _load().generate_html(data)
    assert "make a chart" in html

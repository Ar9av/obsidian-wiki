"""The skill-creator scripts must load on the Python 3.9 floor.

`X | None` annotations are evaluated at definition time before 3.10 unless the
module postpones them, so each script that uses them needs the __future__ import.
"""

from __future__ import annotations

import ast
import runpy
from pathlib import Path

import pytest

SKILL_CREATOR = Path(__file__).resolve().parents[1] / "skills" / "skill-creator"
VIEWER = "eval-viewer/generate_review.py"
RUN_EVAL = "scripts/run_eval.py"
RUN_LOOP = "scripts/run_loop.py"


@pytest.mark.parametrize("script", [VIEWER, RUN_EVAL, RUN_LOOP])
def test_annotations_are_postponed(script: str) -> None:
    # Checked on the source so that every CI leg catches it, not only 3.9.
    tree = ast.parse((SKILL_CREATOR / script).read_text(encoding="utf-8"))
    assert any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )


# run_loop.py is left out: it imports improve_description.py, a separate module.
@pytest.mark.parametrize("script", [VIEWER, RUN_EVAL])
def test_script_loads(script: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(SKILL_CREATOR))
    runpy.run_path(str(SKILL_CREATOR / script), run_name="not_main")

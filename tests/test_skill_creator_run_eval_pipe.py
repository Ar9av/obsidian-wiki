"""run_eval.run_single_query must read the `claude -p` pipe on every OS.

It waited with select.select(), which only takes sockets on Windows: every
query raised WinError 10038, run_eval caught it and counted the query as "not
triggered". The child here is a stand-in script; the pipe and the process are
real.
"""
from __future__ import annotations

import importlib
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "skill-creator"

# Names the command file run_single_query just wrote, as claude would, then
# keeps running like a CLI that goes on to execute the tool.
TRIGGERING_CLAUDE = r'''
import json, pathlib, time
name = next(pathlib.Path(".claude/commands").glob("*.md")).stem
for event in (
    {"type": "content_block_start", "content_block": {"type": "tool_use", "name": "Skill"}},
    {"type": "content_block_delta",
     "delta": {"type": "input_json_delta", "partial_json": json.dumps({"skill": name})}},
):
    print(json.dumps({"type": "stream_event", "event": event}), flush=True)
time.sleep(60)
'''

SILENT_CLAUDE = "import time\ntime.sleep(60)\n"


def _run(monkeypatch, tmp_path: Path, child_source: str, timeout: int):
    monkeypatch.syspath_prepend(str(SKILL_DIR))
    module = importlib.import_module("scripts.run_eval")
    script = tmp_path / "fake_claude.py"
    script.write_text(child_source, encoding="utf-8")
    real_popen = subprocess.Popen
    children = []

    def popen(cmd, **kwargs):
        children.append(real_popen([sys.executable, str(script)], **kwargs))
        return children[-1]

    monkeypatch.setattr(module.subprocess, "Popen", popen)
    triggered = module.run_single_query("a query", "demo", "a demo skill", timeout, str(tmp_path))
    assert children[0].poll() is not None, "child left running"
    return triggered


def test_triggering_stream_is_detected(monkeypatch, tmp_path: Path) -> None:
    assert _run(monkeypatch, tmp_path, TRIGGERING_CLAUDE, timeout=30) is True


def test_silent_child_is_stopped_at_the_timeout(monkeypatch, tmp_path: Path) -> None:
    started = time.monotonic()
    assert _run(monkeypatch, tmp_path, SILENT_CLAUDE, timeout=3) is False
    assert 2.5 < time.monotonic() - started < 30


@pytest.mark.parametrize("child", ["import time\ntime.sleep(1)\n", "import os, time\nos.close(1)\ntime.sleep(1)\n"])
def test_child_closing_the_pipe_without_output(monkeypatch, tmp_path: Path, child: str) -> None:
    assert _run(monkeypatch, tmp_path, child, timeout=30) is False

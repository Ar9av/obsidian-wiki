"""The web viewer's `claude -p` calls must exchange UTF-8, not the locale codec.

`claude -p --output-format json` reads the prompt and writes its JSON as UTF-8.
With subprocess.run(text=True) the prompt was encoded, and the JSON decoded, with
the locale code page (cp1252 on Western Windows): accented answers came back as
mojibake, and a character cp1252 cannot encode (CJK) or a byte it cannot decode
broke the call. The child here is a stand-in script that speaks raw UTF-8 bytes;
the real subprocess.run (and its text handling) is kept.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki import ui_tools

PROMPT = "résumé Ángel 日本語"
ANSWER = "café Ángel — ✓"

FAKE_CLAUDE = r'''
import json, sys
prompt = sys.stdin.buffer.read().decode("utf-8")
out = json.dumps({"result": "ANSWER", "total_cost_usd": 0, "echo": prompt}, ensure_ascii=False)
sys.stdout.buffer.write(out.encode("utf-8"))
'''.replace("ANSWER", ANSWER)


# Writes a byte that is not UTF-8 (and not JSON) where the JSON should be.
STRAY_BYTE_CLAUDE = r'''
import sys
sys.stdout.buffer.write(bytes([0xFF]) + b" not json")
'''


def _use_fake_claude(monkeypatch, tmp_path: Path, body: str = FAKE_CLAUDE) -> None:
    script = tmp_path / "fake_claude.py"
    script.write_text(body, encoding="utf-8")
    real_run = subprocess.run

    def run(cmd, **kwargs):
        return real_run([sys.executable, str(script)], **kwargs)

    monkeypatch.setattr(ui_tools.subprocess, "run", run)


def test_ask_cli_exchanges_utf8(monkeypatch, tmp_path: Path) -> None:
    _use_fake_claude(monkeypatch, tmp_path)
    answer, cost = ui_tools._ask_cli("system", PROMPT, False, "")
    assert answer == ANSWER


def test_agent_job_reads_utf8_output(monkeypatch, tmp_path: Path) -> None:
    _use_fake_claude(monkeypatch, tmp_path)
    job = {"id": "x", "status": "running"}
    monkeypatch.setattr(ui_tools, "_jobs", {"x": job})
    ui_tools._run_job(job, ["claude"], tmp_path)
    assert job["status"] == "done"
    assert job["output"] == ANSWER


def test_ask_cli_reports_undecodable_output(monkeypatch, tmp_path: Path) -> None:
    """A byte the codec cannot decode is an API error, not a raw UnicodeDecodeError."""
    _use_fake_claude(monkeypatch, tmp_path, STRAY_BYTE_CLAUDE)
    with pytest.raises(ui_tools.UiError):
        ui_tools._ask_cli("system", PROMPT, False, "")


def test_agent_job_fails_on_undecodable_output(monkeypatch, tmp_path: Path) -> None:
    """The job finishes as failed instead of its thread dying with it still running."""
    _use_fake_claude(monkeypatch, tmp_path, STRAY_BYTE_CLAUDE)
    job = {"id": "x", "status": "running"}
    monkeypatch.setattr(ui_tools, "_jobs", {"x": job})
    ui_tools._run_job(job, ["claude"], tmp_path)
    assert job["status"] == "failed"

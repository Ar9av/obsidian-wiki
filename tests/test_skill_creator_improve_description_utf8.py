"""improve_description._call_claude must exchange UTF-8 with `claude -p`.

`claude -p` reads the prompt and writes its answer as UTF-8. With
subprocess.run(text=True) alone, the prompt was encoded and the answer decoded
with the locale code page (cp1252 on Western Windows): a skill whose name or
description holds a character cp1252 cannot encode (CJK) killed the stdin
writer thread, and the child then waited until the timeout; accented answers
came back as mojibake. The child here is a stand-in script that speaks raw
UTF-8 bytes; the real subprocess.run (and its text handling) is kept.
"""
from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL_DIR = ROOT / "skills" / "skill-creator"

PROMPT = "résumé Ángel 日本語"
ANSWER = "café Ángel — ✓"

FAKE_CLAUDE = r'''
import sys
prompt = sys.stdin.buffer.read().decode("utf-8")
sys.stdout.buffer.write(("ANSWER|" + prompt).encode("utf-8"))
'''.replace("ANSWER", ANSWER)


def test_call_claude_exchanges_utf8(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.syspath_prepend(str(SKILL_DIR))
    module = importlib.import_module("scripts.improve_description")
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE, encoding="utf-8")
    real_run = subprocess.run

    def run(cmd, **kwargs):
        return real_run([sys.executable, str(script)], **kwargs)

    monkeypatch.setattr(module.subprocess, "run", run)
    assert module._call_claude(PROMPT, None, timeout=20) == f"{ANSWER}|{PROMPT}"

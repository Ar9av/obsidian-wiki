"""Pi uses an extension for session recap and shared Agent Skills for commands."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki import hooks as hk


def hooks(home, action, *args, agent_dir=None):
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    env.pop("PI_CODING_AGENT_DIR", None)
    if agent_dir:
        env["PI_CODING_AGENT_DIR"] = str(agent_dir)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki", "hooks", action, "--agent", "pi", "--json", *args],
        env=env, capture_output=True, text=True, timeout=15,
    )


def test_pi_lifecycle(tmp_path):
    assert hooks(tmp_path, "status").returncode == 1
    installed = hooks(tmp_path, "install")
    assert installed.returncode == 0, installed.stderr
    extension = tmp_path / ".pi/agent/extensions/obsidian-wiki.js"
    assert extension.is_file()
    assert not (tmp_path / ".claude").exists()
    assert not (tmp_path / ".pi/agent/skills").exists()
    assert json.loads(hooks(tmp_path, "install").stdout)["action"] == "unchanged"
    assert json.loads(hooks(tmp_path, "status").stdout)["registered"]
    assert hooks(tmp_path, "install", "--only", "Stop").returncode == 1
    assert hooks(tmp_path, "uninstall").returncode == 0
    assert not extension.exists()
    assert hooks(tmp_path, "uninstall").returncode == 0


def test_pi_upgrade_preserves_local_edits(tmp_path):
    extension = tmp_path / ".pi/agent/extensions/obsidian-wiki.js"
    extension.parent.mkdir(parents=True)
    old = hk._pi_extension(b"// earlier release")
    extension.write_bytes(old)
    status = hooks(tmp_path, "status")
    assert status.returncode == 1 and json.loads(status.stdout)["outdated"]
    assert json.loads(hooks(tmp_path, "install").stdout)["action"] == "updated"
    assert extension.read_bytes() != old
    assert hooks(tmp_path, "status").returncode == 0
    extension.write_bytes(old + b"// local edit")
    for action in ("install", "uninstall"):
        assert hooks(tmp_path, action).returncode == 1
        assert extension.read_bytes() == old + b"// local edit"
    extension.write_bytes(old)
    assert hooks(tmp_path, "uninstall").returncode == 0
    assert not extension.exists()


def test_pi_preserves_foreign_extensions(tmp_path):
    extension = tmp_path / ".pi/agent/extensions/obsidian-wiki.js"
    extension.parent.mkdir(parents=True)
    extension.write_text("// mine")
    for action in ("install", "status", "uninstall"):
        assert hooks(tmp_path, action).returncode == 1
        assert extension.read_text() == "// mine"


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node")
def test_pi_session_recap(tmp_path):
    custom = tmp_path / "pi home"
    installed = hooks(tmp_path, "install", agent_dir=custom)
    assert installed.returncode == 0, installed.stderr
    script = Path(json.loads(installed.stdout)["extension"])
    assert script == custom / "extensions/obsidian-wiki.js"
    module = tmp_path / "extension.mjs"
    shutil.copyfile(script, module)
    subprocess.run(
        ["node", str(Path(__file__).with_name("pi_recap.mjs")), module.as_uri()],
        check=True, timeout=15,
    )

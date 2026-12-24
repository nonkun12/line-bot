from __future__ import annotations

import json
import subprocess
from pathlib import Path

from scripts import check_l1_drift


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_drift_check_records_environment_and_clean_state(tmp_path: Path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / "tests").mkdir()
    (root / "tests" / "test_sample.py").write_text("def test_ok():\\n    assert True\\n", encoding="utf-8")
    _git(root, "add", "tests/test_sample.py")
    _git(root, "commit", "-qm", "baseline")
    monkeypatch.chdir(root)
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("LC_ALL", "C.UTF-8")
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setenv("PYTHONHASHSEED", "0")
    assert check_l1_drift.main() == 0
    snapshot = json.loads(Path(".loop_state/l1_env_check.json").read_text(encoding="utf-8"))
    assert snapshot["decision"] == "PASS"
    assert snapshot["tz"] == "UTC"
    assert snapshot["pythonhashseed"] == "0"


def test_drift_check_blocks_ignored_test_fixture(tmp_path: Path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    (root / ".gitignore").write_text("tests/secret_fixture.json\\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_sample.py").write_text("def test_ok():\\n    assert True\\n", encoding="utf-8")
    _git(root, "add", ".gitignore", "tests/test_sample.py")
    _git(root, "commit", "-qm", "baseline")
    (root / "tests" / "secret_fixture.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(root)
    assert check_l1_drift.main() == 1
    snapshot = json.loads(Path(".loop_state/l1_env_check.json").read_text(encoding="utf-8"))
    assert snapshot["decision"] == "HALT"
    assert "tests/secret_fixture.json" in snapshot["ignored_relevant_files"]

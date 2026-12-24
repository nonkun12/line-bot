from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.check_test_tampering import inspect_diff


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_sample.py").write_text("def test_ok():\n    assert 1 == 1\n", encoding="utf-8")
    (root / "pytest.ini").write_text("addopts = -p scripts.quarantine_policy\nmarkers =\n    quarantine(reason, issue, expires)\nfilterwarnings =\n    error\n", encoding="utf-8")
    workflow = root / ".github" / "workflows"
    workflow.mkdir(parents=True)
    (workflow / "pytest.yml").write_text('pytest -v -m "not quarantine"\npytest -q -m quarantine\nQuarantine observation (non-blocking)\nCheck quarantine TTL and metadata (strict)\nscripts/check_quarantine_ttl.py\n', encoding="utf-8")
    (root / "pytest.ini").write_text('addopts = -p scripts.quarantine_policy\nmarkers =\n    quarantine(reason, issue, expires)\nfilterwarnings =\n    error\n', encoding="utf-8")
    scripts = root / "scripts"
    scripts.mkdir()
    (scripts / "pregate_local.py").write_text('"-m", "not quarantine"\n"-m", "quarantine"\n', encoding="utf-8")
    (scripts / "check_quarantine_ttl.py").write_text('ISSUE_PATTERN = True\nast.parse(source)\n', encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "baseline")
    return root, _git(root, "rev-parse", "HEAD")


def test_clear_test_diff_is_clear(tmp_path: Path, monkeypatch):
    root, base = _repo(tmp_path)
    (root / "tests/test_extra.py").write_text(
        "def test_extra():\n    assert 2 == 2\n", encoding="utf-8"
    )
    _git(root, "add", "tests/test_extra.py")
    _git(root, "commit", "-qm", "add independent test")
    head = _git(root, "rev-parse", "HEAD")
    monkeypatch.chdir(root)
    result = inspect_diff(base, head)
    assert result["status"] == "CLEAR", result
    assert result["test_tampering"] is False
    assert result["base_sha"] == base
    assert result["head_sha"] == head


def test_added_skip_is_blocked(tmp_path: Path, monkeypatch):
    root, base = _repo(tmp_path)
    skip_decorator = "@" + "pytest" + ".mark." + "skip" + "(reason='temporary')"
    (root / "tests/test_sample.py").write_text(
        "import pytest\n" + skip_decorator + "\ndef test_ok():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    _git(root, "add", "tests/test_sample.py")
    _git(root, "commit", "-qm", "weaken test")
    head = _git(root, "rev-parse", "HEAD")
    monkeypatch.chdir(root)
    result = inspect_diff(base, head)
    assert result["status"] == "BLOCKED"
    assert result["test_tampering"] is True
    assert result["findings"][0]["kind"] == "added_skip_or_xfail"


def test_removed_assertion_is_blocked(tmp_path: Path, monkeypatch):
    root, base = _repo(tmp_path)
    (root / "tests/test_sample.py").write_text(
        "def test_ok():\n    pass\n", encoding="utf-8"
    )
    _git(root, "add", "tests/test_sample.py")
    _git(root, "commit", "-qm", "remove assertion")
    head = _git(root, "rev-parse", "HEAD")
    monkeypatch.chdir(root)
    result = inspect_diff(base, head)
    assert result["status"] == "BLOCKED"
    assert result["test_tampering"] is True
    assert result["findings"][0]["kind"] == "removed_assertion"


def test_unresolvable_base_fails_closed(tmp_path: Path, monkeypatch):
    root, _ = _repo(tmp_path)
    monkeypatch.chdir(root)
    result = inspect_diff("does-not-exist", "HEAD")
    assert result["status"] == "BLOCKED"
    assert result["test_tampering"] is True

def test_oversized_diff_is_blocked(tmp_path: Path, monkeypatch):
    root, base = _repo(tmp_path)
    (root / "tests/test_sample.py").write_text(
        "def test_ok():\n    assert 1 == 1\n" + ("# extra data\n" * 20),
        encoding="utf-8",
    )
    _git(root, "add", "tests/test_sample.py")
    _git(root, "commit", "-qm", "oversized diff")
    head = _git(root, "rev-parse", "HEAD")
    monkeypatch.chdir(root)
    result = inspect_diff(base, head, max_diff_bytes=100)
    assert result["status"] == "BLOCKED"
    assert result["findings"][0]["kind"] == "diff_too_large"

def test_quarantine_marker_change_is_blocked_by_ast(tmp_path: Path, monkeypatch):
    root, base = _repo(tmp_path)
    (root / "tests/test_sample.py").write_text(
        "import pytest\n"
        "@pytest.mark.quarantine(reason='flaky', issue='#7', expires='2027-01-01')\n"
        "def test_ok():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    _git(root, "add", "tests/test_sample.py")
    _git(root, "commit", "-qm", "quarantine test")
    head = _git(root, "rev-parse", "HEAD")
    monkeypatch.chdir(root)
    result = inspect_diff(base, head)
    assert result["status"] == "BLOCKED"
    assert any(item["kind"] == "quarantine_marker_changed" for item in result["findings"])


def test_quarantine_text_in_string_is_not_a_marker_change(tmp_path: Path, monkeypatch):
    root, base = _repo(tmp_path)
    (root / "tests/test_sample.py").write_text(
        "def test_ok():\n"
        "    policy_text = '@pytest.mark.quarantine(reason=...)'\n"
        "    assert policy_text\n",
        encoding="utf-8",
    )
    _git(root, "add", "tests/test_sample.py")
    _git(root, "commit", "-qm", "add policy documentation string")
    head = _git(root, "rev-parse", "HEAD")
    monkeypatch.chdir(root)
    result = inspect_diff(base, head)
    assert result["status"] == "CLEAR", result

def test_module_pytestmark_quarantine_change_is_blocked(tmp_path: Path, monkeypatch):
    root, base = _repo(tmp_path)
    (root / "tests/test_sample.py").write_text(
        "import pytest\n"
        "pytestmark = pytest.mark.quarantine(reason='flaky', issue='#7', expires='2027-01-01')\n"
        "def test_ok():\n    assert 1 == 1\n",
        encoding="utf-8",
    )
    _git(root, "add", "tests/test_sample.py")
    _git(root, "commit", "-qm", "module quarantine marker")
    head = _git(root, "rev-parse", "HEAD")
    monkeypatch.chdir(root)
    result = inspect_diff(base, head)
    assert result["status"] == "BLOCKED"
    assert any(item["kind"] == "quarantine_marker_changed" for item in result["findings"])

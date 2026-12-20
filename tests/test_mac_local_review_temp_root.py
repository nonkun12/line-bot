from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import line_development_runtime as runtime


class _FakeCompletions:
    def create(self, **_kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(
            finish_reason="stop",
            message=SimpleNamespace(content="VERDICT: PASS\nNo material findings."),
        )])


def _prepare(monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4:12b")
    monkeypatch.setattr(
        runtime.worker,
        "run",
        lambda _command: SimpleNamespace(returncode=0, stdout="diff --git a/a.py b/a.py\n+value = 1"),
    )
    monkeypatch.setattr(
        "core.local_model_client.create_local_model_client_from_env",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions())),
    )


def _review():
    return runtime._run_mac_local_independent_review("a" * 40, "b" * 40)


def test_tmpdir_inside_repository_does_not_expand_report_root(monkeypatch):
    _prepare(monkeypatch)
    repo_root = Path(runtime.__file__).resolve().parents[1]
    report = repo_root / f".tmp-mac-review-{uuid.uuid4().hex}"
    monkeypatch.setattr(runtime.tempfile, "gettempdir", lambda: str(repo_root))
    monkeypatch.setenv("MAC_LOCAL_REVIEW_REPORT_PATH", str(report))

    with pytest.raises(RuntimeError, match="mac_local_review_report_path_outside_tmp"):
        _review()

    assert not report.exists()


def test_tmpdir_above_repository_does_not_expand_report_root(monkeypatch):
    _prepare(monkeypatch)
    repo_root = Path(runtime.__file__).resolve().parents[1]
    report = repo_root / f".tmp-mac-review-{uuid.uuid4().hex}"
    monkeypatch.setattr(runtime.tempfile, "gettempdir", lambda: str(repo_root.parent))
    monkeypatch.setenv("MAC_LOCAL_REVIEW_REPORT_PATH", str(report))

    with pytest.raises(RuntimeError, match="mac_local_review_report_path_outside_tmp"):
        _review()

    assert not report.exists()


def test_macos_tempfile_area_is_still_allowed(monkeypatch, tmp_path):
    _prepare(monkeypatch)
    monkeypatch.setattr(runtime.tempfile, "gettempdir", lambda: str(tmp_path))
    report = tmp_path / "review.txt"
    monkeypatch.setenv("MAC_LOCAL_REVIEW_REPORT_PATH", str(report))

    assert _review() == "PASS"
    assert report.read_text(encoding="utf-8").startswith("VERDICT: PASS")

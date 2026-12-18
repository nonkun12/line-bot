from __future__ import annotations

import json
from pathlib import Path

from scripts import run_loop_repair


TASK_ID = "bounded-test-repair"
BASE = "a" * 40
FINGERPRINT = "b" * 64


def _git_for_catalog(catalog_path: Path):
    def fake_git(*args):
        if args[0] == "rev-parse":
            return BASE
        if args[0] == "status":
            return ""
        if args[0] == "show":
            return catalog_path.read_text(encoding="utf-8")
        raise AssertionError(f"unexpected git command: {args}")
    return fake_git


def _catalog(tmp_path: Path, *, repair_approved=True):
    path = tmp_path / ".github" / "autonomous-loop-task-catalog.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"tasks": [{
        "id": TASK_ID,
        "instruction": "Add one bounded regression test.",
        "allowed_paths": ["tests/test_example.py"],
        "execution_approved": True,
        "repair_approved": repair_approved,
    }]}), encoding="utf-8")
    return path


def test_recovery_repair_requires_separate_catalog_repair_approval(tmp_path, monkeypatch):
    monkeypatch.setattr(run_loop_repair, "ROOT", tmp_path)
    catalog = _catalog(tmp_path, repair_approved=False)
    monkeypatch.setattr(run_loop_repair, "_git", _git_for_catalog(catalog))
    result = run_loop_repair.run(TASK_ID, tmp_path / "recovery.json", "token")
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "catalog_repair_or_execution_approval_missing"


def test_recovery_repair_requires_recovery_ai_one_shot_decision(tmp_path, monkeypatch):
    monkeypatch.setattr(run_loop_repair, "ROOT", tmp_path)
    catalog = _catalog(tmp_path)
    monkeypatch.setattr(run_loop_repair, "_git", _git_for_catalog(catalog))

    class Store:
        def __init__(self, _path):
            pass
        def task_status(self, _task_id):
            return {
                "held": True,
                "last_category": "test_regression",
                "last_fingerprint": FINGERPRINT,
                "same_fingerprint_attempts": 1,
                "last_decision_action": "HOLD",
            }

    monkeypatch.setattr("scripts.recovery_ai.RecoveryStore", Store)
    result = run_loop_repair.run(TASK_ID, tmp_path / "recovery.json", "token")
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "recovery_state_not_eligible_for_single_repair"


def test_recovery_repair_requires_pre_repair_rea_before_executor(tmp_path, monkeypatch):
    monkeypatch.setattr(run_loop_repair, "ROOT", tmp_path)
    catalog = _catalog(tmp_path)
    monkeypatch.setattr(run_loop_repair, "_git", _git_for_catalog(catalog))

    class Store:
        def __init__(self, _path):
            pass
        def task_status(self, _task_id):
            return {
                "held": False,
                "last_category": "test_regression",
                "last_fingerprint": FINGERPRINT,
                "same_fingerprint_attempts": 1,
                "last_decision_action": "REPAIR_ONCE",
                "resume_requires_review": False,
            }

    monkeypatch.setattr("scripts.recovery_ai.RecoveryStore", Store)
    monkeypatch.setattr("scripts.loop_rea_runner.run_pre_repair_rea", lambda *_a, **_k: {
        "status": "BLOCKED", "base_sha": BASE, "independent": False,
    })
    calls = []
    monkeypatch.setattr("scripts.loop_repair_executor.execute_one_repair",
                        lambda *a, **k: calls.append(True) or {"status": "REPAIR_VERIFIED"})
    result = run_loop_repair.run(TASK_ID, tmp_path / "recovery.json", "token")
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "pre_repair_rea_not_pass"
    assert calls == []



def test_recovery_repair_requires_persisted_repair_once_decision(tmp_path, monkeypatch):
    monkeypatch.setattr(run_loop_repair, "ROOT", tmp_path)
    catalog = _catalog(tmp_path)
    monkeypatch.setattr(run_loop_repair, "_git", _git_for_catalog(catalog))

    class Store:
        def __init__(self, _path):
            pass
        def task_status(self, _task_id):
            return {
                "held": False,
                "last_category": "test_regression",
                "last_fingerprint": FINGERPRINT,
                "same_fingerprint_attempts": 1,
                "last_decision_action": "HOLD",
                "resume_requires_review": False,
            }

    monkeypatch.setattr("scripts.recovery_ai.RecoveryStore", Store)
    result = run_loop_repair.run(TASK_ID, tmp_path / "recovery.json", "token")
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "recovery_state_not_eligible_for_single_repair"

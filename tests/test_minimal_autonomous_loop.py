from __future__ import annotations

import re

import pytest

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from scripts import run_minimal_autonomous_loop as loop
from scripts.run_minimal_autonomous_loop import load_completed, load_tasks, stopped


@pytest.mark.parametrize("record,blocked", [
    ({}, False),
    ({"held": False}, False),
    ({"held": True}, True),
    ({"held": False, "resume_requires_review": True}, True),
    ({"held": False, "resume_requires_review": False}, False),
])
def test_recovery_review_gate_blocks_only_held_or_unreviewed_resumed_tasks(record, blocked):
    from scripts.run_minimal_autonomous_loop import recovery_record_blocks_task

    assert recovery_record_blocks_task(record) is blocked


@pytest.mark.parametrize("record", [
    {"held": "false"},
    {"resume_requires_review": True},
    {"held": False, "resume_requires_review": "false"},
])
def test_recovery_review_gate_fails_closed_on_ambiguous_state(record):
    from scripts.run_minimal_autonomous_loop import recovery_record_blocks_task

    with pytest.raises(ValueError):
        recovery_record_blocks_task(record)


def test_queue_is_nonempty_and_run_limit_is_bounded():
    queue_data = json.loads(loop.QUEUE.read_text(encoding="utf-8"))
    tasks = load_tasks()
    assert tasks
    assert 1 <= queue_data["max_tasks_per_run"] <= 4
    assert all(task["id"] and task["instruction"] and task["allowed_paths"] for task in tasks)


def test_load_tasks_preserves_opaque_signed_orca_approval_for_independent_verification(
    monkeypatch, tmp_path: Path
):
    approval = {
        "schema_version": 1,
        "approval_id": "approval-test-1",
        "task_id": "signed-task",
        "base_sha": "a" * 40,
        "allowed_paths": ["tests/test_signed_task.py"],
        "instruction_sha256": "b" * 64,
        "issued_at": "2026-12-26T00:00:00Z",
        "expires_at": "2026-12-26T00:10:00Z",
        "key_id": "test-key",
        "signature": "opaque-signature",
    }
    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps({
        "max_tasks_per_run": 1,
        "tasks": [{
            "id": "signed-task",
            "instruction": "run the exact signed test",
            "allowed_paths": ["tests/test_signed_task.py"],
            "approval": approval,
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(loop, "QUEUE", queue)

    loaded = load_tasks()

    assert loaded[0]["approval"] == approval
    assert loaded[0]["id"] == approval["task_id"]
    # Loading is transport only; cryptographic verification remains in the
    # guarded runtime and is not inferred from this field's presence.


def test_load_tasks_does_not_synthesize_orca_approval_when_absent(monkeypatch, tmp_path: Path):
    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps({
        "max_tasks_per_run": 1,
        "tasks": [{
            "id": "unsigned-task",
            "instruction": "must remain blocked",
            "allowed_paths": ["tests/test_unsigned_task.py"],
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(loop, "QUEUE", queue)

    loaded = load_tasks()

    assert "approval" not in loaded[0]


def test_registry_preflight_reports_queue_catalog_counts_and_unregistered_ids():
    registered = [{"id": "known-task", "instruction": "test", "allowed_paths": ["tests/test_known.py"], "execution_approved": True}]
    queued = [
        {"id": "known-task", "instruction": "test", "allowed_paths": ["tests/test_known.py"]},
        {"id": "ghost-task", "instruction": "test", "allowed_paths": ["tests/test_ghost.py"]},
    ]

    result = loop.registry_preflight(queued, registered)

    assert result["status"] == "BLOCKED"
    assert result["queue_count"] == 2
    assert result["registered_count"] == 1
    assert result["rejected_tasks"] == [{"id": "ghost-task", "reason": "unregistered_task"}]
    assert "reviewed change" in result["remediation"]
    assert "Do not bypass registry validation" in result["remediation"]


def test_registry_preflight_rejects_duplicate_and_definition_mismatch():
    registered = [{"id": "known-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"], "execution_approved": True}]
    queued = [
        {"id": "known-task", "instruction": "untrusted", "allowed_paths": ["tests/test_known.py"]},
        {"id": "known-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"]},
    ]

    result = loop.registry_preflight(queued, registered)

    assert result["status"] == "BLOCKED"
    assert result["rejected_tasks"] == [
        {"id": "known-task", "reason": "definition_mismatch"},
        {"id": "known-task", "reason": "duplicate_task"},
    ]


def test_registry_preflight_passes_exact_registered_queue():
    task = {"id": "known-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"]}
    result = loop.registry_preflight([task], [{**task, "execution_approved": True}])

    assert result == {
        "status": "PASS",
        "queue_count": 1,
        "registered_count": 1,
        "rejected_tasks": [],
        "remediation": None,
    }




@pytest.mark.parametrize("approval", [None, False, "true", 1, 0])
def test_registry_preflight_rejects_non_boolean_execution_approval(approval):
    task = {"id": "known-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"]}
    catalog_task = {**task, "execution_approved": approval}
    result = loop.registry_preflight([task], [catalog_task])
    assert result["status"] == "BLOCKED"
    assert result["rejected_tasks"] == [{"id": "known-task", "reason": "execution_not_approved"}]


def test_registry_preflight_accepts_exact_true_and_runtime_schema_without_flag():
    task = {"id": "known-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"]}
    result = loop.registry_preflight([task], [{**task, "execution_approved": True}])
    assert result["status"] == "PASS"




@pytest.mark.parametrize("approval", [None, False, "true", 1, 0])
def test_reselect_registered_task_rejects_unapproved_catalog_entry(monkeypatch, approval):
    from types import SimpleNamespace

    task = {"id": "selected-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"]}
    monkeypatch.setattr(
        "core.control_tower_selector.select_next_task",
        lambda *args, **kwargs: SimpleNamespace(next_action="SELECT_REGISTERED_TASK", task_template_id="selected-task", reason_code="selected"),
    )
    selected, reason = loop.reselect_registered_task(
        [task],
        [{**task, "execution_approved": approval}],
        set(),
        set(),
        expected_task_id="selected-task",
        evidence_sha="a" * 40,
        current_head_sha="a" * 40,
    )
    assert selected is None
    assert reason == "execution_not_approved"


def test_reselect_registered_task_accepts_exact_approved_catalog_entry(monkeypatch):
    from types import SimpleNamespace

    task = {"id": "selected-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"]}
    monkeypatch.setattr(
        "core.control_tower_selector.select_next_task",
        lambda *args, **kwargs: SimpleNamespace(next_action="SELECT_REGISTERED_TASK", task_template_id="selected-task", reason_code="selected"),
    )
    selected, reason = loop.reselect_registered_task(
        [task],
        [{**task, "execution_approved": True}],
        set(),
        set(),
        expected_task_id="selected-task",
        evidence_sha="a" * 40,
        current_head_sha="a" * 40,
    )
    assert selected == task
    assert reason == ""

def test_unregistered_queue_task_writes_actionable_block_before_recovery_read(monkeypatch, tmp_path: Path, capsys):
    queued = {"id": "ghost-task", "instruction": "unregistered", "allowed_paths": ["tests/test_ghost.py"]}
    registered = {"id": "known-task", "instruction": "trusted", "allowed_paths": ["tests/test_known.py"]}
    results = tmp_path / "results.jsonl"

    class _Queue:
        def read_text(self, encoding="utf-8"):
            return json.dumps({"max_tasks_per_run": 1, "tasks": [queued]})

    monkeypatch.setattr(loop, "QUEUE", _Queue())
    monkeypatch.setattr(loop, "_git_head", lambda: "a" * 40)
    monkeypatch.setattr(loop, "load_completed", lambda _path: set())
    monkeypatch.setattr(loop, "load_tasks", lambda: [queued])
    monkeypatch.setattr(loop, "_load_registered_catalog", lambda _sha: [{**registered, "execution_approved": True}])
    monkeypatch.setattr(loop.sys, "argv", [
        "run_minimal_autonomous_loop", "--results", str(results), "--state", str(tmp_path / "state.json")
    ])
    monkeypatch.delenv("CONTROL_TOWER_KILL_SWITCH", raising=False)

    assert loop.main() == 80
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[-1])
    output = capsys.readouterr().out
    assert row["failure_reason"] == "control_tower_selector:unregistered_task"
    assert row["registry_preflight"]["queue_count"] == 1
    assert row["registry_preflight"]["registered_count"] == 1
    assert row["registry_preflight"]["rejected_tasks"] == [
        {"id": "ghost-task", "reason": "unregistered_task"}
    ]
    assert "reviewed change" in row["registry_preflight"]["remediation"]
    assert "queue_count=1 registered_count=1" in output
    assert "ghost-task" in output
    assert "remediation=" in output
    assert "Do not bypass registry validation" in output


def test_control_tower_kill_switch_blocks_before_queue_or_task_launch(monkeypatch, tmp_path: Path):
    results = tmp_path / "results.jsonl"
    events = []

    class _Queue:
        def read_text(self, encoding="utf-8"):
            events.append("queue")
            raise AssertionError("queue must not be read while kill switch is enabled")

    monkeypatch.setattr(loop, "QUEUE", _Queue())
    monkeypatch.setattr(loop, "_git_head", lambda: events.append("head") or "a" * 40)
    monkeypatch.setenv("CONTROL_TOWER_KILL_SWITCH", "true")
    monkeypatch.setattr(loop.sys, "argv", ["run_minimal_autonomous_loop", "--results", str(results)])

    assert loop.main() == 80
    assert events == []
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[-1])
    assert row["status"] == "BLOCKED"
    assert row["failure_reason"] == "control_tower_kill_switch_enabled"
    assert row["control_tower"]["orchestration"]["allow_continue"] is False


def test_selection_head_snapshot_precedes_queue_read(monkeypatch):
    events = []

    class _Queue:
        def read_text(self, encoding="utf-8"):
            events.append("queue")
            return json.dumps({"max_tasks_per_run": 1})

    monkeypatch.setattr(loop, "QUEUE", _Queue())
    monkeypatch.setattr(loop, "_git_head", lambda: events.append("head") or "a" * 40)
    monkeypatch.setattr(loop.sys, "argv", ["run_minimal_autonomous_loop", "--max-tasks", "4"])

    try:
        loop.main()
    except SystemExit as exc:
        assert "exceeds queue max_tasks_per_run" in str(exc)
    else:
        raise AssertionError("expected run-limit rejection")

    assert events == ["head", "queue"]


def test_deterministic_target_resolves_when_project_root_is_not_on_sys_path(monkeypatch):
    root_text = str(loop.ROOT)
    monkeypatch.setattr(loop.sys, "path", [entry for entry in loop.sys.path if entry != root_text])
    task = {
        "id": "uhip-confidence-out-of-range-rejection",
        "instruction": "test",
        "allowed_paths": ["uhip/tests/test_schema_contracts.py"],
    }

    assert root_text not in loop.sys.path
    assert loop._deterministic_target_for_task(task) == "uhip/tests/test_schema_contracts.py"
    assert root_text in loop.sys.path


def test_produced_head_rejects_traversal_allowed_paths(monkeypatch):
    monkeypatch.setattr(loop, "_git_head", lambda: "b" * 40)
    monkeypatch.setattr(loop, "_git_checked", lambda *args: (0, "tests/test_a.py"))
    for path in ("../tests/test_a.py", "tests/../core/x.py", "/tmp/x.py", "tests\\\test_a.py"):
        assert loop._verify_produced_head("a" * 40, "b" * 40, [path]) == (False, "allowed_paths_invalid")


def test_produced_head_requires_exact_file_allowlist(monkeypatch):
    monkeypatch.setattr(loop, "_git_head", lambda: "b" * 40)
    monkeypatch.setattr(loop, "_git_checked", lambda *args: (0, "tests/sub/test_a.py"))
    assert loop._verify_produced_head("a" * 40, "b" * 40, ["tests"]) == (False, "diff_outside_allowed_paths")
    monkeypatch.setattr(loop, "_git_checked", lambda *args: (0, "tests/test_a.py"))
    assert loop._verify_produced_head("a" * 40, "b" * 40, ["tests/test_a.py"]) == (True, "")


def test_kill_switch_env(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("AUTONOMOUS_LOOP_STOP", "true")
    assert stopped(tmp_path / "missing-stop-file")


def test_kill_switch_file(tmp_path: Path):
    stop = tmp_path / "stop"
    stop.write_text("STOP\n", encoding="utf-8")
    assert stopped(stop)


def test_no_kill_switch_by_default(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("AUTONOMOUS_LOOP_STOP", raising=False)
    assert not stopped(tmp_path / "missing-stop-file")


def test_unknown_nonempty_stop_value_fails_closed(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("AUTONOMOUS_LOOP_STOP", "STOP")
    assert stopped(tmp_path / "missing")


def test_completed_state_filters_known_task_ids(tmp_path: Path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"version": 1, "completed": ["t1", "t2"]}), encoding="utf-8")
    assert load_completed(state) == {"t1", "t2"}


def test_invalid_completed_state_fails_closed(tmp_path: Path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"version": 1, "completed": "t1"}), encoding="utf-8")
    try:
        load_completed(state)
    except ValueError as exc:
        assert "completed" in str(exc)
    else:
        raise AssertionError("expected invalid state rejection")


class _FakeProcess:
    def __init__(self, env, writer, returncode=0):
        self.pid = 12345
        self.returncode = None
        self._writer = writer
        self._final_returncode = returncode
        writer(env)

    def poll(self):
        if self.returncode is None:
            self.returncode = self._final_returncode
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = self._final_returncode
        return self.returncode


@pytest.mark.parametrize(
    "output,expected",
    [
        ("GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=84", 84),
        ("noise" + chr(10) + "GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=1" + chr(10), 1),
        ("GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=999", None),
        ("GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=abc", None),
        ("untrusted text mentioning returncode=1", None),
        ("", None),
    ],
)
def test_safe_child_worker_exit_code_accepts_only_trusted_bounded_marker(output, expected):
    assert loop._safe_child_worker_exit_code(output) == expected


def test_exit_84_carries_only_receipt_bound_isolated_candidate(monkeypatch, tmp_path: Path):
    task = {
        "id": "isolated-candidate-handoff",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
    }
    base_sha, target_sha = "a" * 40, "b" * 40
    patch_sha, diff_sha = "c" * 64, "d" * 64
    receipt_path = tmp_path / "candidate.receipt.json"
    task_digest = hashlib.sha256(task["id"].encode()).hexdigest()
    instruction_digest = hashlib.sha256(task["instruction"].encode()).hexdigest()
    allowed_digest = hashlib.sha256(
        json.dumps(task["allowed_paths"], ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    changed_paths = ["tests/test_one.py"]
    receipt = {
        "schema": "goal-worker-coordinator-receipt-v1",
        "task_id_sha256": task_digest,
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": allowed_digest,
        "base_sha": base_sha,
        "target_sha": target_sha,
        "patch_sha256": patch_sha,
        "changed_paths": changed_paths,
        "rea_gate": "PASS",
        "rea_diff_sha256": diff_sha,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    goal_worker = {
        "isolation": "PASS",
        "stop_supervisor": "PASS",
        "rea_gate": "PASS",
        "task_id_sha256": task_digest,
        "instruction_sha256": instruction_digest,
        "allowed_paths_sha256": allowed_digest,
        "base_sha": base_sha,
        "target_sha": target_sha,
        "patch_sha256": patch_sha,
        "changed_paths": changed_paths,
        "receipt_path": str(receipt_path),
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
    postgen = {
        "status": "PASS",
        "base_sha": base_sha,
        "target_sha": target_sha,
        "diff_sha256": diff_sha,
        "diagnostic_only": False,
        "gate_stage": "pre_publish",
        "publish_gate_passed": False,
    }
    monkeypatch.setattr(loop, "_git_head", lambda: base_sha)
    monkeypatch.setattr(loop, "_verify_isolated_candidate_commit", lambda *args: (True, ""))
    monkeypatch.setattr(
        loop, "_verify_produced_head",
        lambda *_args: (_ for _ in ()).throw(AssertionError("provisional candidate must not require HEAD checkout")),
    )

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        Path(env["AUTONOMOUS_SUMMARY_PATH"]).write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "HOLD",
            "exit_code": 84,
            "base_sha": base_sha,
            "produced_sha": base_sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
            "goal_worker": goal_worker,
            "post_generation_rea": postgen,
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=84)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "PASS"
    assert result["exit_code"] == 0
    assert result["base_sha"] == base_sha
    assert result["produced_sha"] == target_sha
    assert result["goal_worker"] == goal_worker
    assert result["post_generation_rea"] == postgen
    assert result["post_generation_rea"]["publish_gate_passed"] is False
    assert result["failure_reason"] == ""


def test_invalid_summary_halts(monkeypatch, tmp_path: Path):
    task = {"id": "invalid-summary-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    monkeypatch.setattr(loop, "_git_head", lambda: "a" * 40)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        summary.write_text("[]", encoding="utf-8")
        return _FakeProcess(env, lambda _: None)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)
    assert result["status"] == "FAIL"
    assert result["failure_reason"] == "summary_not_object"


def _write_blocked_summary(env, summary: Path, *, rea: dict[str, object], sha: str) -> None:
    summary.write_text(
        json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "BLOCKED",
            "exit_code": 80,
            "base_sha": sha,
            "produced_sha": sha,
            "task_id": "blocked-summary-test",
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
            "failure_reason": "control_tower_rea:test_block",
            "rea": rea,
        }),
        encoding="utf-8",
    )


def test_blocked_summary_requires_authority_denials(monkeypatch, tmp_path: Path):
    task = {"id": "blocked-summary-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    sha = "a" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        _write_blocked_summary(env, summary, rea={
            "gate": "BLOCKED",
            "reason_code": "test_block",
            "execution_authorized": True,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }, sha=sha)
        return _FakeProcess(env, lambda _: None, returncode=80)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)
    assert result["status"] == "FAIL"
    assert result["failure_reason"] == "blocked_summary_rea_evidence_invalid"


def test_valid_blocked_summary_remains_blocked(monkeypatch, tmp_path: Path):
    task = {"id": "blocked-summary-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    sha = "a" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        _write_blocked_summary(env, summary, rea={
            "gate": "BLOCKED",
            "reason_code": "test_block",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }, sha=sha)
        return _FakeProcess(env, lambda _: None, returncode=80)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)
    assert result["status"] == "BLOCKED"
    assert result["exit_code"] == 80
    assert result["failure_reason"] == "control_tower_rea:test_block"
    assert result["rea"]["execution_authorized"] is False


def test_blocked_summary_failure_reason_must_match_rea_evidence(monkeypatch, tmp_path: Path):
    task = {"id": "blocked-summary-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    sha = "a" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        _write_blocked_summary(env, summary, rea={
            "gate": "BLOCKED",
            "reason_code": "test_block",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }, sha=sha)
        payload = json.loads(summary.read_text(encoding="utf-8"))
        payload["failure_reason"] = ""
        summary.write_text(json.dumps(payload), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=80)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)
    assert result["status"] == "FAIL"
    assert result["failure_reason"] == "blocked_summary_failure_reason_invalid"


def _write_changed_pass_summary(env, summary: Path, *, base_sha: str, target_sha: str, postgen=None) -> None:
    payload = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "status": "PASS",
        "exit_code": 0,
        "base_sha": base_sha,
        "produced_sha": target_sha,
        "task_id": env["AUTONOMOUS_TASK_ID"],
        "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
    }
    if postgen is not None:
        payload["post_generation_rea"] = postgen
    summary.write_text(json.dumps(payload), encoding="utf-8")


def test_changed_pass_requires_exact_post_generation_rea_evidence(monkeypatch, tmp_path: Path):
    task = {"id": "changed-pass-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    base_sha, target_sha = "a" * 40, "b" * 40
    shas = iter([base_sha, target_sha])
    monkeypatch.setattr(loop, "_git_head", lambda: next(shas))
    monkeypatch.setattr(loop, "_verify_produced_head", lambda *_args: (True, ""))

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        _write_changed_pass_summary(env, summary, base_sha=base_sha, target_sha=target_sha)
        return _FakeProcess(env, lambda _: None)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "FAIL"
    assert result["failure_reason"] == "post_generation_rea_missing_or_invalid"


def test_changed_pass_preserves_hash_bound_post_generation_rea(monkeypatch, tmp_path: Path):
    task = {"id": "changed-pass-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    base_sha, target_sha = "a" * 40, "b" * 40
    shas = iter([base_sha, target_sha])
    monkeypatch.setattr(loop, "_git_head", lambda: next(shas))
    monkeypatch.setattr(loop, "_verify_produced_head", lambda *_args: (True, ""))
    postgen = {
        "status": "PASS",
        "base_sha": base_sha,
        "target_sha": target_sha,
        "diff_sha256": "c" * 64,
        "diagnostic_only": False,
        "gate_stage": "pre_publish",
        "publish_gate_passed": True,
    }

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        _write_changed_pass_summary(
            env, summary, base_sha=base_sha, target_sha=target_sha, postgen=postgen
        )
        return _FakeProcess(env, lambda _: None)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "PASS"
    assert result["post_generation_rea"] == postgen


def test_no_change_is_not_pass(monkeypatch, tmp_path: Path):
    task = {"id": "no-change-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    sha = "b" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        summary.write_text(
            json.dumps({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "PASS",
                "exit_code": 0,
                "base_sha": sha,
                "produced_sha": sha,
                "task_id": task["id"],
                "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
            }),
            encoding="utf-8",
        )
        return _FakeProcess(env, lambda _: None)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)
    assert result["status"] == "NO_CHANGE"
    assert result["failure_reason"] == "no_change"


def _capture_task_provider_env(monkeypatch, tmp_path: Path, task: dict[str, object], capture_keys: set[str] | None = None) -> tuple[dict[str, str], dict[str, object]]:
    observed: dict[str, str] = {}
    sha = "e" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        provider_keys = capture_keys or {
            "GROQ_API_KEY",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GOOGLE_API_KEY",
            "GEMINI_API_KEY",
            "OPENROUTER_API_KEY",
            "DEEPSEEK_API_KEY",
            "MISTRAL_API_KEY",
            "COHERE_API_KEY",
        }
        observed.update({key: env[key] for key in provider_keys if key in env})
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        summary.write_text(
            json.dumps({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "PASS",
                "exit_code": 0,
                "base_sha": sha,
                "produced_sha": sha,
                "task_id": task["id"],
                "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
            }),
            encoding="utf-8",
        )
        return _FakeProcess(env, lambda _: None)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)
    return observed, result


def test_distributed_loop_child_preserves_local_gemma4_provider_identity(monkeypatch, tmp_path: Path):
    task = {
        "id": "review-coverage-gap-703fa3c06b",
        "instruction": "新しい回帰テストを1件追加してください。変更は指定テストファイル1つだけ。",
        "allowed_paths": ["tests/test_project_registry.py"],
    }
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")

    runtime_env, result = _capture_task_provider_env(
        monkeypatch, tmp_path, task,
        capture_keys={
            "AUTONOMOUS_RUN_SOURCE", "RSI_MODEL_PROVIDER",
            "RSI_LOCAL_TASK_MODEL_NAME", "RSI_LOCAL_MODEL_BASE_URL",
            "RSI_LOCAL_MODEL_PROTOCOL",
        },
    )

    assert result["status"] == "NO_CHANGE"
    assert runtime_env == {
        "AUTONOMOUS_RUN_SOURCE": "distributed-loop",
        "RSI_MODEL_PROVIDER": "litert-lm",
        "RSI_LOCAL_TASK_MODEL_NAME": "gemma4-e2b",
        "RSI_LOCAL_MODEL_BASE_URL": "http://127.0.0.1:9379/v1",
        "RSI_LOCAL_MODEL_PROTOCOL": "openai-compatible",
    }


def test_review_coverage_gap_model_task_retains_provider_credentials(monkeypatch, tmp_path: Path):
    task = {
        "id": "review-coverage-gap-703fa3c06b",
        "instruction": (
            "新しい回帰テストを1件追加してください。"
            "変更は指定テストファイル1つだけ。"
        ),
        "allowed_paths": ["tests/test_project_registry.py"],
    }
    monkeypatch.setenv("GROQ_API_KEY", "test-only-sentinel")

    provider_env, result = _capture_task_provider_env(monkeypatch, tmp_path, task)

    assert result["status"] == "NO_CHANGE"
    assert provider_env["GROQ_API_KEY"] == "test-only-sentinel"


def test_malformed_review_coverage_gap_does_not_retain_provider_credentials(monkeypatch, tmp_path: Path):
    task = {
        "id": "review-coverage-gap-703fa3c06b",
        "instruction": "Run a generic task.",
        "allowed_paths": ["tests/test_project_registry.py"],
    }
    monkeypatch.setenv("GROQ_API_KEY", "test-only-sentinel")

    provider_env, result = _capture_task_provider_env(monkeypatch, tmp_path, task)

    assert result["status"] == "NO_CHANGE"
    assert provider_env == {}


def test_deterministic_task_subprocess_has_no_provider_credentials(monkeypatch, tmp_path: Path):
    task = {
        "id": "uhip-confidence-out-of-range-rejection",
        "instruction": "Run the bounded schema contract task.",
        "allowed_paths": ["uhip/tests/test_schema_contracts.py"],
    }
    monkeypatch.setenv("GROQ_API_KEY", "test-only-sentinel")
    monkeypatch.setenv("OPENAI_API_KEY", "test-only-sentinel")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-only-sentinel")

    provider_env, result = _capture_task_provider_env(monkeypatch, tmp_path, task)

    assert result["status"] == "NO_CHANGE"
    assert provider_env == {}


def test_unmapped_task_keeps_provider_credentials_for_its_own_policy(monkeypatch, tmp_path: Path):
    task = {
        "id": "future-model-assisted-task",
        "instruction": "Run a non-deterministic task.",
        "allowed_paths": ["tests/test_line_development_runtime.py"],
    }
    monkeypatch.setenv("GROQ_API_KEY", "test-only-sentinel")

    provider_env, result = _capture_task_provider_env(monkeypatch, tmp_path, task)

    assert result["status"] == "NO_CHANGE"
    assert provider_env["GROQ_API_KEY"] == "test-only-sentinel"


def test_summary_identity_mismatch_halts(monkeypatch, tmp_path: Path):
    task = {"id": "identity-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    shas = iter(["c" * 40, "d" * 40])
    monkeypatch.setattr(loop, "_git_head", lambda: next(shas))

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        summary.write_text(
            json.dumps({
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "PASS",
                "exit_code": 0,
                "base_sha": "c" * 40,
                "produced_sha": "d" * 40,
                "task_id": "wrong-task",
                "run_nonce": "wrong-nonce",
            }),
            encoding="utf-8",
        )
        return _FakeProcess(env, lambda _: None)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)
    assert result["status"] == "FAIL"
    assert result["failure_reason"] == "summary_identity_mismatch"


def test_reselection_uses_fresh_head_and_registered_definition():
    queued = [
        {"id": "t1", "instruction": "one", "allowed_paths": ["tests/test_one.py"]},
        {"id": "t2", "instruction": "two", "allowed_paths": ["tests/test_two.py"]},
    ]
    catalog = [{**task, "execution_approved": True} for task in queued]
    selected, reason = loop.reselect_registered_task(
        queued,
        catalog,
        {"t1"},
        set(),
        expected_task_id="t2",
        evidence_sha="b" * 40,
        current_head_sha="b" * 40,
    )
    assert selected == queued[1]
    assert reason == ""


def test_reselection_blocks_when_head_changes_between_tasks():
    queued = [{"id": "t2", "instruction": "two", "allowed_paths": ["tests/test_two.py"]}]
    selected, reason = loop.reselect_registered_task(
        queued, list(queued), set(), set(),
        expected_task_id="t2",
        evidence_sha="b" * 40,
        current_head_sha="c" * 40,
    )
    assert selected is None
    assert reason == "policy_blocked"


def test_reselection_blocks_if_recovery_hold_appears_between_tasks():
    queued = [{"id": "t2", "instruction": "two", "allowed_paths": ["tests/test_two.py"]}]
    selected, reason = loop.reselect_registered_task(
        queued, list(queued), set(), {"t2"},
        expected_task_id="t2",
        evidence_sha="b" * 40,
        current_head_sha="b" * 40,
    )
    assert selected is None
    assert reason == "task_held"


def test_reselection_blocks_if_queue_definition_differs_from_catalog():
    queued = [{"id": "t2", "instruction": "unreviewed", "allowed_paths": ["tests/test_two.py"]}]
    catalog = [{"id": "t2", "instruction": "reviewed", "allowed_paths": ["tests/test_two.py"], "execution_approved": True}]
    selected, reason = loop.reselect_registered_task(
        queued, catalog, set(), set(),
        expected_task_id="t2",
        evidence_sha="b" * 40,
        current_head_sha="b" * 40,
    )
    assert selected is None
    assert reason == "definition_mismatch"

def test_main_rejects_queue_limit(monkeypatch, tmp_path: Path):
    queue = tmp_path / "queue.json"
    queue.write_text('{"max_tasks_per_run": 1}', encoding="utf-8")
    monkeypatch.setattr(loop, "QUEUE", queue)
    monkeypatch.setattr(loop.sys, "argv", ["loop", "--max-tasks", "2", "--state", str(tmp_path / "loop-state.json"), "--results", str(tmp_path / "results.jsonl")])
    try:
        loop.main()
    except SystemExit as exc:
        assert "max_tasks_per_run=1" in str(exc)
    else:
        raise AssertionError("expected queue limit rejection")


def test_produced_head_rejects_rename_from_protected_path_into_allowed_test(monkeypatch):
    monkeypatch.setattr(loop, "_git_head", lambda: "b" * 40)
    calls = []

    def fake_git_checked(*args):
        calls.append(args)
        if args[0] == "merge-base":
            return 0, ""
        if args[:3] == ("diff", "--no-renames", "--name-only"):
            # Git reports both sides of a rename when rename detection is disabled.
            return 0, "core/x.py\ntests/test_y.py"
        raise AssertionError(f"unexpected git command: {args!r}")

    monkeypatch.setattr(loop, "_git_checked", fake_git_checked)
    result = loop._verify_produced_head(
        "a" * 40,
        "b" * 40,
        ["tests/test_y.py"],
    )

    assert result == (False, "diff_outside_allowed_paths")
    assert ("diff", "--no-renames", "--name-only", "a" * 40, "b" * 40) in calls



def test_final_outcome_classifies_success_only_when_all_gates_pass():
    assert loop.classify_final_outcome(
        ["PASS"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="success",
    ) == ("COMPLETED", "required_gates_passed")


def test_final_outcome_reports_no_change_without_claiming_completion():
    assert loop.classify_final_outcome(
        ["NO_CHANGE"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
    ) == ("NO_CHANGE", "all_tasks_no_change")


def test_final_outcome_mixed_pass_and_no_change_is_completed():
    assert loop.classify_final_outcome(
        ["PASS", "NO_CHANGE"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="success",
    ) == ("COMPLETED", "required_gates_passed")


def test_final_outcome_preserves_explicit_queue_empty_as_not_run():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        queue_empty=True,
    ) == ("NOT_RUN", "queue_empty")


def test_final_outcome_blocks_held_queue_without_claiming_completion():
    assert loop.classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        all_tasks_held=True,
    ) == ("BLOCKED", "all_pending_tasks_held")

def test_final_outcome_classifies_empty_runtime_queue_with_held_catalog_as_blocked():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="success",
        all_tasks_held=True,
        queue_completed=0,
        queue_total=0,
    ) == ("BLOCKED", "all_pending_tasks_held")


def test_final_outcome_classifies_counted_held_runtime_queue_as_blocked():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="success",
        all_tasks_held=True,
        queue_completed=0,
        queue_total=1,
    ) == ("BLOCKED", "all_pending_tasks_held")


def test_final_outcome_held_catalog_takes_precedence_over_empty_runtime_queue():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="success",
        queue_empty=True,
        all_tasks_held=True,
        queue_completed=0,
        queue_total=0,
    ) == ("BLOCKED", "all_pending_tasks_held")


def test_final_outcome_blocks_held_queue_when_post_run_gate_fails():
    assert loop.classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="failure",
        sheets_outcome="success",
        all_tasks_held=True,
    ) == ("BLOCKED", "held_queue_post_run_gate_failed:state")


def test_final_outcome_fails_when_task_status_is_not_successful():
    assert loop.classify_final_outcome(
        ["FAIL"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
    ) == ("FAILED", "task_status:FAIL")


def test_final_outcome_fails_when_recovery_persistence_gate_fails():
    assert loop.classify_final_outcome(
        ["PASS"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="failure",
    ) == ("FAILED", "post_run_gate_failed:recovery_ai_persistence")


def test_final_outcome_blocks_missing_task_evidence():
    assert loop.classify_final_outcome(
        [],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
    ) == ("BLOCKED", "missing_task_evidence")


def test_final_outcome_queue_empty_blocks_recovery_persistence_failure():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="failure",
        queue_empty=True,
    ) == ("BLOCKED", "queue_empty_post_run_gate_failed:recovery_ai_persistence")


def test_final_outcome_held_queue_blocks_recovery_persistence_failure():
    assert loop.classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="failure",
        all_tasks_held=True,
    ) == ("BLOCKED", "held_queue_post_run_gate_failed:recovery_ai_persistence")

def test_final_outcome_queue_empty_blocks_empty_recovery_persistence_outcome():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="",
        queue_empty=True,
    ) == ("BLOCKED", "queue_empty_post_run_gate_failed:recovery_ai_persistence")


def test_final_outcome_held_queue_blocks_empty_recovery_persistence_outcome():
    assert loop.classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="",
        all_tasks_held=True,
    ) == ("BLOCKED", "held_queue_post_run_gate_failed:recovery_ai_persistence")

def test_distributed_loop_workflow_owner_max4_label_uses_four_task_limit():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    assert 'elif [ "${EVENT_NAME}" = "pull_request_target" ]; then\n            # The owner-only distributed-loop-max4 label requests a bounded four-task run.\n            expected="4"' in workflow
    assert 'requested="${MAX_TASKS:-1}"' in workflow



def test_rea_block_prevents_minimal_loop_task_execution(monkeypatch, tmp_path: Path):
    from types import SimpleNamespace

    sha = "a" * 40
    task = {
        "id": "rea-block-regression",
        "instruction": "must not execute",
        "allowed_paths": ["tests/test_one.py"],
    }
    queue = tmp_path / "queue.json"
    queue.write_text('{"max_tasks_per_run": 1}', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    state = tmp_path / "loop-state.json"

    monkeypatch.setattr(loop, "QUEUE", queue)
    monkeypatch.setattr(loop, "load_completed", lambda _path: set())
    monkeypatch.setattr(loop, "load_tasks", lambda: [task])
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "_load_registered_catalog", lambda _sha: [{**task, "execution_approved": True}])
    monkeypatch.setattr(
        loop.sys,
        "argv",
        [
            "run_minimal_autonomous_loop",
            "--max-tasks",
            "1",
            "--state",
            str(state),
            "--results",
            str(results),
        ],
    )

    from scripts import (
        control_tower_loop_adapter,
        control_tower_loop_observer,
        control_tower_orchestrator,
        rea_control_tower_adapter,
        recovery_ai_loop_adapter,
    )
    from scripts.recovery_ai import RecoveryStore

    monkeypatch.setattr(RecoveryStore, "task_status", lambda self, _task_id: {})
    monkeypatch.setattr(
        RecoveryStore, "aggregate_hold_status", lambda self: {"state": "CLEAR"}
    )
    monkeypatch.setattr(
        "scripts.rea_artifact_runtime.evaluate_and_record_runtime_artifact",
        lambda summary, **_kwargs: {
            "status": "NO_CHANGE",
            "reason_code": "no_artifact_change",
            "evidence_sha256": "d" * 64,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    monkeypatch.setattr(
        RecoveryStore, "aggregate_hold_status", lambda self: {"state": "CLEAR"}
    )
    monkeypatch.setattr(
        "scripts.rea_artifact_runtime.evaluate_and_record_runtime_artifact",
        lambda summary, **_kwargs: {
            "status": "NO_CHANGE",
            "evidence_sha256": "d" * 64,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    monkeypatch.setattr(
        "core.control_tower_selector.select_next_task",
        lambda *args, **kwargs: SimpleNamespace(
            next_action="SELECT_REGISTERED_TASK",
            task_template_id=task["id"],
            reason_code="selected",
        ),
    )
    monkeypatch.setattr(
        control_tower_loop_adapter,
        "authorize_registered_task",
        lambda *_args: (True, "authorized"),
    )
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "prepare_rea_evidence",
        lambda _root, expected_sha: {
            "gate": "BLOCKED",
            "reason_code": "test_block",
            "target_sha": expected_sha,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "rea_evidence_is_valid_pass",
        lambda *_args, **_kwargs: False,
    )
    persisted = []
    monkeypatch.setattr(
        recovery_ai_loop_adapter,
        "record_loop_outcome",
        lambda _path, result, **_kwargs: persisted.append(("recovery", result["status"])) or {"recorded": False, "reason": "preflight_blocked_not_task_failure"},
    )
    monkeypatch.setattr(
        control_tower_loop_observer,
        "record_loop_observation",
        lambda _path, result, **_kwargs: persisted.append(("control_tower", result["status"])) or {"recorded": True, "proposal_executable": False},
    )
    monkeypatch.setattr(
        control_tower_orchestrator,
        "coordinate_outcome",
        lambda result: {"phase": "STOP", "next_action": "STOP_AND_REPORT", "reason_code": "rea_blocked", "allow_continue": False, "repair_executed": False},
    )
    monkeypatch.setattr(
        loop,
        "run_task",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("run_task must not be called when REA is BLOCKED")
        ),
    )

    assert loop.main() == 1
    rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["status"] == "BLOCKED"
    assert rows[0]["exit_code"] == 80
    assert rows[0]["failure_reason"] == "control_tower_rea:test_block"
    assert rows[0]["recovery_ai"] == {"recorded": False, "reason": "preflight_blocked_not_task_failure"}
    assert rows[0]["control_tower"]["recorded"] is True
    assert rows[0]["control_tower"]["orchestration"]["allow_continue"] is False
    assert persisted == [("recovery", "BLOCKED"), ("control_tower", "BLOCKED")]


def test_rea_adapter_exception_blocks_minimal_loop_task_execution(monkeypatch, tmp_path: Path):
    from types import SimpleNamespace

    sha = "a" * 40
    task = {
        "id": "rea-block-regression",
        "instruction": "must not execute",
        "allowed_paths": ["tests/test_one.py"],
    }
    queue = tmp_path / "queue.json"
    queue.write_text('{"max_tasks_per_run": 1}', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    state = tmp_path / "loop-state.json"

    monkeypatch.setattr(loop, "QUEUE", queue)
    monkeypatch.setattr(loop, "load_completed", lambda _path: set())
    monkeypatch.setattr(loop, "load_tasks", lambda: [task])
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "_load_registered_catalog", lambda _sha: [{**task, "execution_approved": True}])
    monkeypatch.setattr(
        loop.sys,
        "argv",
        [
            "run_minimal_autonomous_loop",
            "--max-tasks",
            "1",
            "--state",
            str(state),
            "--results",
            str(results),
        ],
    )

    from scripts import control_tower_loop_adapter, rea_control_tower_adapter
    from scripts.recovery_ai import RecoveryStore

    monkeypatch.setattr(RecoveryStore, "task_status", lambda self, _task_id: {})
    monkeypatch.setattr(
        "core.control_tower_selector.select_next_task",
        lambda *args, **kwargs: SimpleNamespace(
            next_action="SELECT_REGISTERED_TASK",
            task_template_id=task["id"],
            reason_code="selected",
        ),
    )
    monkeypatch.setattr(
        control_tower_loop_adapter,
        "authorize_registered_task",
        lambda *_args: (True, "authorized"),
    )
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "prepare_rea_evidence",
        lambda _root, expected_sha: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "rea_evidence_is_valid_pass",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        loop,
        "run_task",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("run_task must not be called when REA is BLOCKED")
        ),
    )

    # The result row keeps the REA-specific exit code, while the shared
    # post-run orchestration path returns its fail-closed process exit code.
    assert loop.main() == 1
    rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["status"] == "BLOCKED"
    assert rows[0]["exit_code"] == 80
    assert rows[0]["failure_reason"] == "control_tower_rea:rea_adapter_error"
    assert rows[0]["rea"]["reason_code"] == "rea_adapter_error"
    assert rows[0]["rea"]["execution_authorized"] is False
    # A preflight block is not counted as a task failure, but Control Tower
    # must still persist the BLOCKED observation for auditability.
    recovery_state = json.loads((tmp_path / "recovery-ai-state.json").read_text(encoding="utf-8"))
    assert recovery_state["tasks"] == {}
    assert recovery_state["state_updated_at"]
    assert (tmp_path / "control-tower-observations.jsonl").exists()


def test_authorization_denial_skips_rea_and_clears_task_evidence(monkeypatch, tmp_path: Path):
    from types import SimpleNamespace

    sha = "a" * 40
    task = {
        "id": "rea-block-regression",
        "instruction": "must not execute",
        "allowed_paths": ["tests/test_one.py"],
    }
    queue = tmp_path / "queue.json"
    queue.write_text('{"max_tasks_per_run": 1}', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    state = tmp_path / "loop-state.json"

    monkeypatch.setattr(loop, "QUEUE", queue)
    monkeypatch.setattr(loop, "load_completed", lambda _path: set())
    monkeypatch.setattr(loop, "load_tasks", lambda: [task])
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "_load_registered_catalog", lambda _sha: [{**task, "execution_approved": True}])
    monkeypatch.setattr(
        loop.sys,
        "argv",
        [
            "run_minimal_autonomous_loop",
            "--max-tasks",
            "1",
            "--state",
            str(state),
            "--results",
            str(results),
        ],
    )

    from scripts import control_tower_loop_adapter, rea_control_tower_adapter
    from scripts.recovery_ai import RecoveryStore

    monkeypatch.setattr(RecoveryStore, "task_status", lambda self, _task_id: {})
    monkeypatch.setattr(
        "core.control_tower_selector.select_next_task",
        lambda *args, **kwargs: SimpleNamespace(
            next_action="SELECT_REGISTERED_TASK",
            task_template_id=task["id"],
            reason_code="selected",
        ),
    )
    monkeypatch.setattr(
        control_tower_loop_adapter,
        "authorize_registered_task",
        lambda *_args: (False, "authorization_denied"),
    )
    rea_calls = []
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "prepare_rea_evidence",
        lambda _root, expected_sha: rea_calls.append(expected_sha),
    )
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "rea_evidence_is_valid_pass",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        loop,
        "run_task",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("run_task must not be called when REA is BLOCKED")
        ),
    )

    assert loop.main() == 1
    rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["failure_reason"] == "control_tower_gate:authorization_denied"
    assert rows[0].get("rea") is None
    assert rea_calls == []


def test_orchestrator_gates_successful_loop_on_exact_evidence(monkeypatch, tmp_path: Path):
    from types import SimpleNamespace

    from scripts import (
        control_tower_loop_adapter,
        control_tower_loop_observer,
        rea_control_tower_adapter,
        recovery_ai_loop_adapter,
    )
    from scripts.recovery_ai import RecoveryStore

    sha = "a" * 40
    nonce = "c" * 32
    task = {
        "id": "integration-success",
        "instruction": "test-only integration fixture",
        "allowed_paths": ["tests/test_one.py"],
    }
    queue = tmp_path / "queue.json"
    queue.write_text('{"max_tasks_per_run": 1}', encoding="utf-8")
    results = tmp_path / "results.jsonl"
    state = tmp_path / "loop-state.json"

    monkeypatch.setattr(loop, "QUEUE", queue)
    monkeypatch.setattr(loop, "load_completed", lambda _path: set())
    monkeypatch.setattr(loop, "load_tasks", lambda: [task])
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "_load_registered_catalog", lambda _sha: [{**task, "execution_approved": True}])
    monkeypatch.setattr(
        loop.sys,
        "argv",
        [
            "run_minimal_autonomous_loop",
            "--max-tasks",
            "1",
            "--state",
            str(state),
            "--results",
            str(results),
        ],
    )
    monkeypatch.setattr(RecoveryStore, "task_status", lambda self, _task_id: {})
    monkeypatch.setattr(
        RecoveryStore, "aggregate_hold_status", lambda self: {"state": "CLEAR"}
    )
    monkeypatch.setattr(loop, "artifact_stop_state", lambda _stop_file: "INACTIVE")
    monkeypatch.setattr(
        "scripts.rea_artifact_runtime.evaluate_and_record_runtime_artifact",
        lambda summary, **_kwargs: {
            "status": "NO_CHANGE",
            "reason_code": "no_artifact_change",
            "evidence_sha256": "d" * 64,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
    )
    monkeypatch.setattr(
        "core.control_tower_selector.select_next_task",
        lambda *args, **kwargs: SimpleNamespace(
            next_action="SELECT_REGISTERED_TASK",
            task_template_id=task["id"],
            reason_code="selected",
        ),
    )
    monkeypatch.setattr(
        control_tower_loop_adapter,
        "authorize_registered_task",
        lambda *_args: (True, "authorized"),
    )
    rea = {
        "gate": "PASS",
        "mode": "OBSERVE_ONLY",
        "target_sha": sha,
        "critical_count": 0,
        "blocking_count": 0,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
        "scanner_status": "PASS",
        "finding_count": 0,
        "findings_truncated": False,
        "findings": [],
    }
    monkeypatch.setattr(
        rea_control_tower_adapter,
        "prepare_rea_evidence",
        lambda _root, expected_sha: {**rea, "target_sha": expected_sha},
    )
    monkeypatch.setattr(
        loop,
        "run_task",
        lambda *_args, **_kwargs: {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "run_index": 1,
            "task_id": task["id"],
            "run_nonce": nonce,
            "status": "NO_CHANGE",
            "exit_code": 0,
            "base_sha": sha,
            "produced_sha": sha,
            "failure_reason": "no_change",
        },
    )
    recovery_evidence = {
        "task_id": task["id"],
        "base_sha": sha,
        "produced_sha": sha,
        "run_nonce": nonce,
    }
    monkeypatch.setattr(
        recovery_ai_loop_adapter,
        "record_loop_outcome",
        lambda _path, result, **_kwargs: {
            "recorded": True,
            "verified": True,
            "status": result["status"],
            "evidence": recovery_evidence,
        },
    )
    monkeypatch.setattr(
        control_tower_loop_observer,
        "record_loop_observation",
        lambda _path, result, **_kwargs: {
            "recorded": True,
            "observed_status": result["status"],
            "proposal_executable": False,
        },
    )

    # Verified NO_CHANGE is reported as a clean terminal outcome. It is not
    # counted as a completed task and must not be rewritten as a Recovery AI failure.
    assert loop.main() == 0
    rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    assert rows[0]["status"] == "NO_CHANGE"
    assert rows[0]["failure_reason"] == "no_change"
    assert rows[0]["rea"] == rea
    assert rows[0]["recovery_ai"]["evidence"] == recovery_evidence
    assert rows[0]["control_tower"]["orchestration"]["reason_code"] == "verified_no_change"
    assert rows[0]["control_tower"]["orchestration"]["next_action"] == "REPORT_NO_CHANGE"
    assert rows[0]["control_tower"]["orchestration"]["allow_continue"] is False



def test_registered_catalog_never_trusts_queue_entries(monkeypatch):
    sha = "a" * 40
    queue_only_id = "queue-only-unreviewed-task"
    reviewed_id = "reviewed-catalog-task"
    catalog = {
        "version": 1,
        "tasks": [{
            "id": reviewed_id,
            "instruction": "Use dummy data and change one test only.",
            "allowed_paths": ["tests/test_example.py"],
            "execution_approved": True,
        }],
    }
    calls = []

    def fake_git_checked(*args):
        calls.append(args)
        assert args[0] == "show"
        assert args[1] == f"{sha}:.github/autonomous-loop-task-catalog.json"
        return 0, json.dumps(catalog)

    monkeypatch.setattr(loop, "_git_checked", fake_git_checked)
    registered = loop._load_registered_catalog(sha)

    assert [task["id"] for task in registered] == [reviewed_id]
    assert registered[0]["execution_approved"] is True
    assert queue_only_id not in {task["id"] for task in registered}
    assert len(calls) == 1


def test_distributed_loop_candidate_publisher_pushes_the_evidence_sha_not_worktree_head():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    candidate_step = workflow.split("      - name: Publish isolated REA candidate for independent verification", 1)[1]
    candidate_step = candidate_step.split("\n      - name:", 1)[0]
    assert 'head_sha = rows[0].get("produced_sha")' in candidate_step
    assert '["git", "cat-file", "-e", head_sha + "^{commit}"]' in candidate_step
    assert 'f"{head_sha}:refs/heads/{branch}"' in candidate_step
    assert 'f"HEAD:refs/heads/{branch}"' not in candidate_step


def test_isolated_candidate_commit_requires_exact_base_and_allowed_diff(monkeypatch):
    calls = []

    def fake_git_checked(*args):
        calls.append(args)
        if args[:2] == ("cat-file", "-e"):
            return 0, ""
        if args and args[0] == "rev-parse":
            return 0, "a" * 40
        if args[:3] == ("diff", "--no-renames", "--name-only"):
            return 0, "tests/test_one.py\n"
        if args[:2] == ("diff", "--check"):
            return 0, ""
        raise AssertionError(args)

    monkeypatch.setattr(loop, "_git_checked", fake_git_checked)
    assert loop._verify_isolated_candidate_commit(
        "a" * 40, "b" * 40, ["tests/test_one.py"]
    ) == (True, "")
    assert ("rev-parse", "b" * 40 + "^") in calls


def test_distributed_loop_workflow_normalizes_empty_held_catalog_to_not_run():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    assert 'held_queue = Path("/tmp/autonomous-loop-held-tasks").is_file()' in workflow
    assert '(queue_empty or held_queue) and not statuses' in workflow
    assert 'statuses = ["NOT_RUN"]' in workflow


def test_postrun_verifier_distinguishes_catalog_block_from_invalid_evidence():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-loop-postrun.yml").read_text(encoding="utf-8")
    assert '"catalog_exhausted_held:"' in workflow
    assert '"catalog_exhausted_review_pending:"' in workflow
    assert '"catalog_exhausted_mixed:"' in workflow
    assert 'CATALOG_BLOCKED: ${{ steps.verify.outputs.catalog_blocked }}' in workflow
    assert 'BLOCKED（保留・レビュー待ち。人の確認が必要）' in workflow
    assert 'post_generation_rea' in workflow
    assert 'attestation.get("target_sha") == produced_sha' in workflow
    assert 're.fullmatch(r"[0-9a-f]{64}", attestation["diff_sha256"])' in workflow
    assert 'attestation.get("gate_stage") == "pre_publish"' in workflow
    assert 'attestation.get("publish_gate_passed") is True' in workflow
    assert 'sha_identity_valid' in workflow


@pytest.mark.parametrize(
    "result,expected",
    [
        ({"status": "FAIL", "failure_reason": "provider_rate_limited"}, "provider_rate_limited"),
        ({"status": "FAIL", "failure_reason": "HTTP status=503"}, "provider_service_unavailable"),
        ({"status": "FAIL", "failure_reason": "APIConnectionError"}, "provider_network_transient"),
        ({"status": "FAIL", "failure_reason": "HTTP status=400"}, None),
        ({"status": "FAIL", "failure_reason": "unauthorized status=401"}, None),
        ({"status": "FAIL", "failure_reason": "pytest failed"}, None),
        ({"status": "BLOCKED", "failure_reason": "status=503"}, None),
    ],
)
def test_transient_retry_code_is_allowlisted_and_fail_closed(result, expected):
    from scripts.run_minimal_autonomous_loop import transient_retry_code

    assert transient_retry_code(result) == expected


def test_transient_retry_code_recognizes_allowlisted_local_ollama_transport_failures():
    from scripts.run_minimal_autonomous_loop import transient_retry_code

    assert transient_retry_code({
        "status": "FAIL",
        "failure_reason": (
            "append_only_test_retry_failed:LocalModelError:"
            "local_model_error=local_model_request_TimeoutError"
        ),
    }) == "provider_network_transient"
    assert transient_retry_code({
        "status": "FAIL",
        "failure_reason": (
            "append_only_test_retry_failed:LocalModelError:"
            "local_model_error=local_model_http_503"
        ),
    }) == "provider_service_unavailable"
    assert transient_retry_code({
        "status": "FAIL",
        "failure_reason": (
            "append_only_test_retry_failed:LocalModelError:"
            "local_model_response_content_missing"
        ),
    }) is None


def test_transient_retry_requires_unchanged_head_and_clean_worktree():
    from scripts.run_minimal_autonomous_loop import retry_is_safe

    result = {
        "status": "FAIL",
        "failure_reason": "provider_service_unavailable status=503",
        "base_sha": "a" * 40,
        "produced_sha": "a" * 40,
    }
    assert retry_is_safe(result, current_head="a" * 40, working_tree_clean=True)
    assert not retry_is_safe(result, current_head="b" * 40, working_tree_clean=True)
    assert not retry_is_safe(result, current_head="a" * 40, working_tree_clean=False)
    result["failure_reason"] = "HTTP status=400"
    assert not retry_is_safe(result, current_head="a" * 40, working_tree_clean=True)


def test_distributed_loop_does_not_inject_metered_model_credentials():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")

    # Inspect the actual task execution environment plus inherited env.
    # The separate test-only Policy-admit step is intentionally out of scope.
    assert workflow.count("id: run_task") == 1
    jobs_section = workflow.split("jobs:", 1)[1]
    job_section = jobs_section.split("  minimal-loop:", 1)[1]
    job_env_and_steps = job_section.split("    steps:", 1)
    assert len(job_env_and_steps) == 2
    job_header, steps = job_env_and_steps
    workflow_env_match = re.search(r"(?ms)^env:\n((?:^[ \t]+.*\n)*)", workflow)
    workflow_env = workflow_env_match.group(1) if workflow_env_match else ""
    job_env_match = re.search(r"(?ms)^    env:\n((?:^      .*\n)*)", job_header)
    job_env = job_env_match.group(1) if job_env_match else ""

    run_task_marker = "      - name: Run one bounded autonomous task\n"
    assert steps.count(run_task_marker) == 1
    run_task = steps.split(run_task_marker, 1)[1].split("\n      - name:", 1)[0]
    execution_config = "\n".join((workflow_env, job_env, run_task))

    for credential in (
        "GROQ_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
    ):
        assert credential not in execution_config

    # OpenCode remains optional; direct Gemma 4 E2B LiteRT-LM is the local fallback.
    assert "RSI_MODEL_PROVIDER:" in run_task
    assert "RSI_MODEL_PROVIDER: litert-lm" in run_task
    assert "opencode-ollama" not in run_task
    assert "OPENCODE_LOCAL_INFERENCE_VERIFIED:" in run_task
    assert "RSI_LOCAL_MODEL_BASE_URL: http://127.0.0.1:9379/v1" in run_task
    assert "RSI_LOCAL_MODEL_PROTOCOL: openai-compatible" in run_task
    assert "RSI_LOCAL_TASK_MODEL_NAME: gemma4-e2b" in run_task


def test_lfm3_shadow_advisory_is_disabled_by_default(monkeypatch, tmp_path):
    def unexpected(*args, **kwargs):
        raise AssertionError("LFM3 must not run unless explicitly enabled")

    monkeypatch.setattr(loop.subprocess, "run", unexpected)
    assert loop.run_lfm3_shadow_advisory(
        {"AUTONOMOUS_RECOVERY_STATE_PATH": str(tmp_path / "recovery.json")},
        tmp_path,
    ) is None
    assert not (tmp_path / "lfm3-rea-shadow.jsonl").exists()


def test_lfm3_shadow_advisory_reuses_recovery_path_and_writes_non_authoritative_audit(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace

    recovery_path = tmp_path / "actual-recovery.json"
    audit_path = tmp_path / "audit" / "lfm3.jsonl"
    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen["env"] = kwargs["env"]
        return SimpleNamespace(
            stdout=json.dumps({
                "gate": "REVIEW_ONLY",
                "reason_code": "structured_classification_received",
                "execution_authorized": False,
            }),
            returncode=0,
        )

    monkeypatch.setattr(loop.subprocess, "run", fake_run)
    record = loop.run_lfm3_shadow_advisory(
        {
            "RSI_LFM3_SHADOW_ENABLED": "1",
            "RSI_LFM3_SHADOW_AUDIT_PATH": str(audit_path),
            "AUTONOMOUS_RECOVERY_STATE_PATH": str(recovery_path),
        },
        tmp_path,
    )

    assert seen["env"]["AUTONOMOUS_RECOVERY_STATE_PATH"] == str(recovery_path)
    assert seen["command"][-1].endswith("scripts/run_lfm3_rea_shadow.py")
    assert record["gate"] == "REVIEW_ONLY"
    assert record["mode"] == "SHADOW_ONLY"
    assert record["execution_authorized"] is False
    assert record["patch_authorized"] is False
    row = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[0])
    assert row["gate"] == "REVIEW_ONLY"
    assert "classification" not in row
    assert "reason" not in row


def test_lfm3_shadow_advisory_never_runs_in_github_actions(monkeypatch, tmp_path):
    def unexpected(*args, **kwargs):
        raise AssertionError("local LFM3 must not run in GitHub Actions")

    monkeypatch.setattr(loop.subprocess, "run", unexpected)
    assert loop.run_lfm3_shadow_advisory(
        {"RSI_LFM3_SHADOW_ENABLED": "1", "GITHUB_ACTIONS": "true"},
        tmp_path,
    ) is None
    assert not (tmp_path / "lfm3-rea-shadow.jsonl").exists()


def test_artifact_stop_state_includes_shared_emergency_stop(monkeypatch, tmp_path):
    from core import emergency_stop, immediate_stop

    monkeypatch.delenv("AUTONOMOUS_LOOP_STOP", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(emergency_stop, "local_stop_active", lambda _root: False)
    monkeypatch.setattr(immediate_stop.ImmediateStopController, "is_stopped", lambda self: False)
    monkeypatch.setattr(emergency_stop, "get_status", lambda _repo, _token: True)

    assert loop.artifact_stop_state(tmp_path / "missing-stop-file") == "ACTIVE"


def test_artifact_stop_state_unknown_when_shared_status_cannot_be_verified(monkeypatch, tmp_path):
    from core import emergency_stop, immediate_stop

    monkeypatch.delenv("AUTONOMOUS_LOOP_STOP", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(emergency_stop, "local_stop_active", lambda _root: False)
    monkeypatch.setattr(immediate_stop.ImmediateStopController, "is_stopped", lambda self: False)

    def unavailable(_repo, _token):
        raise RuntimeError("network unavailable")

    monkeypatch.setattr(emergency_stop, "get_status", unavailable)
    assert loop.artifact_stop_state(tmp_path / "missing-stop-file") == "UNKNOWN"


def _run_local_policy_catalog_fixture(
    tmp_path, monkeypatch, sha, *,
    task_id="review-coverage-gap-0123456789",
    test_path=None,
    task_already_registered=False,
):
    from scripts.autonomous_task_target_allowlist import TARGETS

    if test_path is None:
        test_path = TARGETS[0][1]
    instruction = "Append one deterministic pytest test."
    base_tasks = [{
        "id": "reviewed-existing-task",
        "instruction": "Existing reviewed task.",
        "allowed_paths": ["tests/test_example.py"],
        "execution_approved": True,
    }]
    target_task = {
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }
    if task_already_registered:
        base_tasks.append(target_task)
    catalog_path = tmp_path / "policy-catalog.json"
    report_path = tmp_path / "policy-report.json"
    catalog = {"version": 1, "tasks": (
        list(base_tasks) if task_already_registered else [*base_tasks, target_task]
    )}
    catalog_bytes = (json.dumps(catalog, ensure_ascii=False, sort_keys=True, indent=2)).encode()
    catalog_path.write_bytes(catalog_bytes)
    report_path.write_text(json.dumps({
        "status": "POLICY_ADMITTED",
        "policy_version": "test-only-append-v1",
        "admitted_task_id": task_id,
        "admitted_allowed_path": test_path,
        "base_sha": sha,
        "local_model_inference_verified": True,
        "local_model_provider": "litert-lm",
        "local_model_name": "gemma4-e2b",
        "admitted_catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
    }), encoding="utf-8")
    queue_path = tmp_path / "queue.json"
    queue_path.write_text(json.dumps({"tasks": [{
        "id": task_id, "instruction": instruction, "allowed_paths": [test_path],
    }]}), encoding="utf-8")
    monkeypatch.setattr(loop, "QUEUE", queue_path)
    monkeypatch.setattr(loop, "POLICY_ADMISSION_CATALOG_PATH", catalog_path)
    monkeypatch.setattr(loop, "POLICY_ADMISSION_REPORT_PATH", report_path)
    monkeypatch.setattr(loop, "_git_checked", lambda *args: (0, json.dumps({"tasks": base_tasks})))
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(catalog_path))
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "true")
    return task_id


def test_registered_catalog_blocks_run_local_task_when_provider_is_unavailable(tmp_path, monkeypatch):
    sha = "b" * 40
    _run_local_policy_catalog_fixture(tmp_path, monkeypatch, sha)
    monkeypatch.delenv("LOCAL_MODEL_INFERENCE_VERIFIED")

    with pytest.raises(ValueError, match="run_local_policy_provider_required"):
        loop._load_registered_catalog(sha)


def test_registered_catalog_accepts_verified_free_local_gemma4_without_hosted_api(tmp_path, monkeypatch):
    sha = "d" * 40
    _run_local_policy_catalog_fixture(tmp_path, monkeypatch, sha)

    registered = loop._load_registered_catalog(sha)

    assert len(registered) == 2
    assert registered[0]["id"] == "reviewed-existing-task"
    assert registered[1]["id"] == "review-coverage-gap-0123456789"
    assert registered[1]["execution_approved"] is True
    assert registered[1]["repair_approved"] is False


def test_registered_catalog_accepts_exact_owner_approved_obsidian_task_id(tmp_path, monkeypatch):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    test_path = next(
        allowed_test for source_path, allowed_test in TARGETS
        if source_path == "core/obsidian.py"
    )
    sha = "e" * 40
    _run_local_policy_catalog_fixture(
        tmp_path, monkeypatch, sha, task_id=task_id, test_path=test_path,
        task_already_registered=True,
    )

    registered = loop._load_registered_catalog(sha)

    assert registered[-1]["id"] == task_id
    assert registered[-1]["allowed_paths"] == [test_path]
    assert registered[-1]["execution_approved"] is True
    assert registered[-1]["repair_approved"] is False


def test_registered_catalog_accepts_exact_render_client_test_only_task(tmp_path, monkeypatch):
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    test_path = "tests/test_render_client.py"
    sha = "a" * 40
    _run_local_policy_catalog_fixture(
        tmp_path, monkeypatch, sha, task_id=task_id, test_path=test_path,
        task_already_registered=True,
    )

    registered = loop._load_registered_catalog(sha)

    assert registered[-1]["id"] == task_id
    assert registered[-1]["allowed_paths"] == [test_path]
    assert registered[-1]["execution_approved"] is True
    assert registered[-1]["repair_approved"] is False


def test_registered_catalog_rejects_render_client_test_path_for_other_task(tmp_path, monkeypatch):
    sha = "b" * 40
    _run_local_policy_catalog_fixture(
        tmp_path, monkeypatch, sha, task_id="other-render-client-test-task",
        test_path="tests/test_render_client.py",
    )

    with pytest.raises(ValueError, match="run_local_policy_target_not_allowlisted"):
        loop._load_registered_catalog(sha)


@pytest.mark.parametrize("task_id", ["", "../escape", "contains space", "x" * 101])
def test_registered_catalog_rejects_malformed_policy_task_ids(tmp_path, monkeypatch, task_id):
    sha = "f" * 40
    _run_local_policy_catalog_fixture(tmp_path, monkeypatch, sha, task_id=task_id)

    with pytest.raises(ValueError, match="run_local_policy_target_not_allowlisted"):
        loop._load_registered_catalog(sha)


def test_registered_catalog_rejects_mutated_run_local_policy_catalog(tmp_path, monkeypatch):
    sha = "c" * 40
    _run_local_policy_catalog_fixture(tmp_path, monkeypatch, sha)
    catalog_path = loop.POLICY_ADMISSION_CATALOG_PATH
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["tasks"][-1]["instruction"] = "tampered instruction"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    with pytest.raises(ValueError, match="run_local_policy_evidence_mismatch"):
        loop._load_registered_catalog(sha)



def test_valid_model_provider_block_remains_blocked(monkeypatch, tmp_path: Path):
    task = {"id": "provider-block-test", "instruction": "test", "allowed_paths": ["tests/test_one.py"]}
    sha = "a" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        summary = Path(env["AUTONOMOUS_SUMMARY_PATH"])
        summary.write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "BLOCKED",
            "exit_code": 83,
            "base_sha": sha,
            "produced_sha": sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
            "failure_reason": "model_provider_gate:local_adapter_unavailable",
            "gate_evidence": {
                "gate": "BLOCKED", "gate_name": "model_provider",
                "reason_code": "local_adapter_unavailable", "exit_code": 83,
                "execution_authorized": False, "patch_authorized": False,
                "hold_clear_authorized": False, "merge_deploy_authorized": False,
            },
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=83)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "BLOCKED"
    assert result["exit_code"] == 83
    assert result["failure_reason"] == "model_provider_gate:local_adapter_unavailable"
    assert result["gate_evidence"]["gate_name"] == "model_provider"


def test_run_task_keeps_exact_instruction_and_passes_rag_as_advisory_context(monkeypatch, tmp_path):
    task = {
        "id": "review-coverage-gap-0123456789",
        "instruction": "Append one reviewed pytest test.",
        "allowed_paths": ["tests/test_minimal_autonomous_loop.py"],
    }
    sha = "a" * 40
    captured = {}
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "run_lfm3_shadow_advisory", lambda *args, **kwargs: None)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "issue_comment")
    monkeypatch.setenv("AUTONOMOUS_POLICY_DISPATCH_SOURCE", "manual")
    monkeypatch.setenv("RECOVERY_RAG_DB_PATH", str(tmp_path / "rag.sqlite3"))
    monkeypatch.setenv("RECOVERY_RAG_NAMESPACE", "distributed-loop")
    monkeypatch.setattr(
        "scripts.recovery_rag.build_task_context",
        lambda *args, **kwargs: "recovery history",
    )
    monkeypatch.setattr(
        "scripts.rea_rag.build_rea_context",
        lambda *args, **kwargs: "REA history",
    )
    monkeypatch.setattr(
        "scripts.rea_rag.build_rea_regression_test_proposals",
        lambda *args, **kwargs: "REA regression proposal",
    )

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        captured.update(env)
        Path(env["AUTONOMOUS_SUMMARY_PATH"]).write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "BLOCKED",
            "exit_code": 83,
            "base_sha": sha,
            "produced_sha": sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
            "failure_reason": "model_provider_gate:local_adapter_unavailable",
            "gate_evidence": {
                "gate": "BLOCKED", "gate_name": "model_provider",
                "reason_code": "local_adapter_unavailable", "exit_code": 83,
                "execution_authorized": False, "patch_authorized": False,
                "hold_clear_authorized": False, "merge_deploy_authorized": False,
            },
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=83)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert captured["DEV_INSTRUCTION"] == task["instruction"]
    assert "recovery history" in captured["DEV_ADVISORY_CONTEXT"]
    assert "REA history" in captured["DEV_ADVISORY_CONTEXT"]
    assert "REA regression proposal" in captured["DEV_ADVISORY_CONTEXT"]
    assert result["instruction_sha256"] == hashlib.sha256(
        task["instruction"].encode("utf-8")
    ).hexdigest()


@pytest.mark.parametrize(
    ("event_name", "policy_dispatch", "expected"),
    [
        ("schedule", "", False),
        ("workflow_dispatch", "30m_scheduler", False),
        ("workflow_dispatch", "manual", True),
    ],
)
def test_scheduler_dispatch_preserves_exact_catalog_instruction_for_approval(
    monkeypatch, event_name, policy_dispatch, expected
):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    monkeypatch.setenv("AUTONOMOUS_POLICY_DISPATCH_SOURCE", policy_dispatch)

    assert loop._advisory_history_enabled() is expected



@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("run_local_policy_evidence_mismatch", "run_local_policy_evidence_mismatch"),
        ("versioned task catalog unavailable", "valueerror"),
        ("", "runtimeerror"),
    ],
)
def test_safe_catalog_failure_reason_exposes_only_bounded_reason_codes(message, expected):
    exc = ValueError(message) if message else RuntimeError()
    assert loop._safe_catalog_failure_reason(exc) == expected


def test_final_outcome_allows_skipped_recovery_persistence_for_verified_no_change_only():
    assert loop.classify_final_outcome(
        ["NO_CHANGE"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
    ) == ("NO_CHANGE", "all_tasks_no_change")


def test_final_outcome_does_not_allow_skipped_recovery_persistence_for_pass():
    assert loop.classify_final_outcome(
        ["PASS"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
    ) == ("FAILED", "post_run_gate_failed:recovery_ai_persistence")


def test_final_outcome_does_not_allow_skipped_recovery_persistence_for_mixed_results():
    assert loop.classify_final_outcome(
        ["NO_CHANGE", "PASS"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
    ) == ("FAILED", "post_run_gate_failed:recovery_ai_persistence")


def test_final_outcome_pre_execution_blocked_never_downgrades_to_queue_empty():
    outcome, reason = loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
        queue_empty=True,
        pre_execution_blocked=True,
    )
    assert (outcome, reason) == ("BLOCKED", "pre_execution_blocked")


def test_final_outcome_queue_empty_accepts_skipped_recovery_persistence_as_noop():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
        queue_empty=True,
    ) == ("NOT_RUN", "queue_empty")


def test_final_outcome_held_queue_accepts_skipped_recovery_persistence_without_clearing_hold():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
        all_tasks_held=True,
        queue_completed=0,
        queue_total=0,
    ) == ("BLOCKED", "all_pending_tasks_held")

@pytest.mark.parametrize("recovery_outcome", ["failure", "", "unknown"])
def test_final_outcome_queue_empty_fails_closed_for_non_success_recovery_outcomes(recovery_outcome):
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome=recovery_outcome,
        queue_empty=True,
    ) == ("BLOCKED", "queue_empty_post_run_gate_failed:recovery_ai_persistence")


@pytest.mark.parametrize("recovery_outcome", ["failure", "", "unknown"])
def test_final_outcome_held_queue_fails_closed_for_non_success_recovery_outcomes(recovery_outcome):
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome=recovery_outcome,
        all_tasks_held=True,
        queue_completed=0,
        queue_total=0,
    ) == ("BLOCKED", "held_queue_post_run_gate_failed:recovery_ai_persistence")


def test_final_outcome_all_held_takes_precedence_over_empty_queue():
    assert loop.classify_final_outcome(
        ["NOT_RUN"],
        loop_outcome="success",
        publish_outcome="success",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="skipped",
        queue_empty=True,
        all_tasks_held=True,
        queue_completed=0,
        queue_total=0,
    ) == ("BLOCKED", "all_pending_tasks_held")


def test_distributed_loop_exit80_sets_pre_execution_blocked_marker():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    exit80_block = workflow.split('if [ "$loop_rc" -eq 80 ]', 1)[1].split("fi", 1)[0]
    assert "touch /tmp/autonomous-loop-pre-execution-blocked" in exit80_block
    assert 'pre_execution_blocked = Path("/tmp/autonomous-loop-pre-execution-blocked").is_file()' in workflow
    assert "pre_execution_blocked=pre_execution_blocked" in workflow


def test_artifact_stop_state_reports_safe_reason_while_failing_closed(monkeypatch, tmp_path, capsys):
    from core import emergency_stop
    from core.immediate_stop import ImmediateStopController

    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(loop, "stopped", lambda _path: False)
    monkeypatch.setattr(emergency_stop, "local_stop_active", lambda _root: False)
    monkeypatch.setattr(
        ImmediateStopController, "is_stopped", lambda self: False
    )
    monkeypatch.setattr(
        emergency_stop,
        "get_status",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("github_http_403")),
    )

    assert loop.artifact_stop_state(tmp_path / "stop") == "UNKNOWN"
    captured = capsys.readouterr()
    assert "EMERGENCY_STOP=UNVERIFIABLE reason=github_http_403" in captured.err
    assert "test-token" not in captured.err


def test_artifact_stop_state_does_not_emit_untrusted_exception_text(monkeypatch, tmp_path, capsys):
    from core import emergency_stop
    from core.immediate_stop import ImmediateStopController

    monkeypatch.setenv("GITHUB_REPOSITORY", "nonkun12/line-bot")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.setattr(loop, "stopped", lambda _path: False)
    monkeypatch.setattr(emergency_stop, "local_stop_active", lambda _root: False)
    monkeypatch.setattr(ImmediateStopController, "is_stopped", lambda self: False)
    monkeypatch.setattr(
        emergency_stop,
        "get_status",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("token=do-not-print")),
    )

    assert loop.artifact_stop_state(tmp_path / "stop") == "UNKNOWN"
    captured = capsys.readouterr()
    assert "reason=RuntimeError" in captured.err
    assert "do-not-print" not in captured.err




def test_safe_child_worker_failure_code_reads_explicit_worker_failure_marker():
    output = "GOAL_WORKER_SANDBOX=CHILD_STDOUT " + json.dumps(
        "GOAL_WORKER_FAILURE_CODE=invalid_change_count_repair_failed"
    )
    assert loop._safe_child_worker_failure_code(output) == "invalid_change_count_repair_failed"


def test_safe_child_worker_failure_code_extracts_only_allowlisted_codes():
    output = chr(10).join([
        'GOAL_WORKER_SANDBOX=CHILD_STDERR ' + json.dumps('RuntimeError: existing_test_missing'),
        'GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=1',
    ])
    assert loop._safe_child_worker_failure_code(output) == 'existing_test_missing'


def test_safe_child_worker_failure_code_ignores_untrusted_plain_output_and_secrets():
    secret = 'ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456'
    output = '\n'.join([
        'RuntimeError: provider_service_unavailable ' + secret,
        'GOAL_WORKER_SANDBOX=CHILD_STDERR ' + json.dumps('RuntimeError: token=' + secret),
    ])
    assert loop._safe_child_worker_failure_code(output) is None


def test_safe_child_worker_failure_code_ignores_malformed_markers():
    assert loop._safe_child_worker_failure_code(
        'GOAL_WORKER_SANDBOX=CHILD_STDERR {not-json provider_service_unavailable'
    ) is None


def test_safe_child_worker_failure_code_never_promotes_transient_retry_signals():
    output = 'GOAL_WORKER_SANDBOX=CHILD_STDERR ' + json.dumps('provider_service_unavailable')
    assert loop._safe_child_worker_failure_code(output) is None


def test_run_task_persists_explicit_invalid_change_count_worker_failure_code(monkeypatch, tmp_path):
    task = {
        "id": "invalid-change-count-worker-failure-test",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
    }
    sha = "c" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "run_lfm3_shadow_advisory", lambda *args, **kwargs: None)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        marker = "GOAL_WORKER_SANDBOX=CHILD_STDOUT " + json.dumps(
            "GOAL_WORKER_FAILURE_CODE=invalid_change_count_repair_failed"
        ) + "\n"
        kwargs["stdout"].write(marker)
        Path(env["AUTONOMOUS_SUMMARY_PATH"]).write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "FAIL",
            "exit_code": 1,
            "base_sha": sha,
            "produced_sha": sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=1)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "FAIL"
    assert result["failure_code"] == "invalid_change_count_repair_failed"
    assert result["child_failure_code"] == "invalid_change_count_repair_failed"


def test_run_task_records_unknown_child_exit_as_bounded_failure_evidence(monkeypatch, tmp_path):
    task = {
        "id": "child-exit-without-marker-test",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
    }
    sha = "d" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "run_lfm3_shadow_advisory", lambda *args, **kwargs: None)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        kwargs["stdout"].write("GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=1\n")
        kwargs["stdout"].write("untrusted child output must not be copied\n")
        Path(env["AUTONOMOUS_SUMMARY_PATH"]).write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "FAIL",
            "exit_code": 1,
            "base_sha": sha,
            "produced_sha": sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=1)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "FAIL"
    assert result["failure_evidence"] == {
        "reason_code": "child_worker_exit_without_safe_failure_marker",
        "exception_class": "Unknown",
        "raw_output_included": False,
        "diagnostics": {"worker_returncode": 1},
    }
    assert "untrusted child output" not in json.dumps(result)


def test_run_task_preserves_safe_child_failure_code_without_raw_output(monkeypatch, tmp_path):
    task = {
        "id": "child-failure-evidence-test",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
    }
    sha = "a" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "run_lfm3_shadow_advisory", lambda *args, **kwargs: None)
    secret = "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456"

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        marker = "GOAL_WORKER_SANDBOX=CHILD_STDERR " + json.dumps(
            "RuntimeError: existing_test_missing token=" + secret
        ) + "\n"
        kwargs["stdout"].write(marker)
        Path(env["AUTONOMOUS_SUMMARY_PATH"]).write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "FAIL",
            "exit_code": 1,
            "base_sha": sha,
            "produced_sha": sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=1)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "FAIL"
    assert result["failure_reason"] == "existing_test_missing"
    assert result["failure_code"] == "existing_test_missing"
    assert secret not in json.dumps(result)


def test_run_task_forwards_only_existing_signed_orca_approval(monkeypatch, tmp_path):
    task = {
        "id": "signed-orca-task",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
        "approval": {
            "schema_version": 1,
            "approval_id": "approval-123",
            "task_id": "signed-orca-task",
            "base_sha": "a" * 40,
            "allowed_paths": ["tests/test_one.py"],
            "instruction_sha256": "b" * 64,
            "issued_at": "2026-12-25T00:00:00Z",
            "expires_at": "2026-12-25T00:10:00Z",
            "key_id": "test-key",
            "signature": "signature",
        },
    }
    captured = {}
    monkeypatch.setattr(loop, "_git_head", lambda: "a" * 40)
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", '{"test-key":"public"}')
    monkeypatch.delenv("ORCA_SIGNED_TASK_APPROVAL_JSON", raising=False)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        captured.update(env)
        return _FakeProcess(env, lambda _: None, returncode=1)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert json.loads(captured["ORCA_SIGNED_TASK_APPROVAL_JSON"]) == task["approval"]
    assert captured["ORCA_APPROVAL_PUBLIC_KEYS_JSON"] == '{"test-key":"public"}'


def test_run_task_does_not_inherit_unrelated_orca_approval(monkeypatch, tmp_path):
    task = {
        "id": "unsigned-task",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
    }
    captured = {}
    monkeypatch.setattr(loop, "_git_head", lambda: "a" * 40)
    monkeypatch.setenv("ORCA_SIGNED_TASK_APPROVAL_JSON", '{"task_id":"stale-task"}')

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        captured.update(env)
        return _FakeProcess(env, lambda _: None, returncode=1)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert "ORCA_SIGNED_TASK_APPROVAL_JSON" not in captured

def test_run_task_preserves_safe_runtime_error_code_from_summary(monkeypatch, tmp_path):
    task = {
        "id": "runtime-error-summary-test",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
    }
    sha = "b" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: sha)
    monkeypatch.setattr(loop, "run_lfm3_shadow_advisory", lambda *args, **kwargs: None)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        Path(env["AUTONOMOUS_SUMMARY_PATH"]).write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "FAIL",
            "exit_code": 1,
            "base_sha": sha,
            "produced_sha": sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
            "runtime_error_code": "worker_sandbox_launch_failed",
            "runtime_error_class": "WorkerSandboxError",
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=1)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["status"] == "FAIL"
    assert result["failure_reason"] == "worker_sandbox_launch_failed"
    assert result["failure_evidence"] == {
        "reason_code": "worker_sandbox_launch_failed",
        "exception_class": "WorkerSandboxError",
        "raw_output_included": False,
    }


def test_safe_runtime_failure_evidence_rejects_unbounded_or_raw_payload():
    assert loop._safe_runtime_failure_evidence({
        "failure_evidence": {
            "reason_code": "worker_execution_not_patch_ready",
            "exception_class": "WorkerSandboxError",
            "raw_output_included": False,
            "raw_output": "must not escape",
        }
    }) == {
        "reason_code": "worker_execution_not_patch_ready",
        "exception_class": "WorkerSandboxError",
        "raw_output_included": False,
    }
    assert loop._safe_runtime_failure_evidence({
        "runtime_error_code": "bad code",
        "runtime_error_class": "WorkerSandboxError",
    }) is None


def test_goal_worker_candidate_evidence_failure_keeps_canonical_recovery_code(monkeypatch, tmp_path: Path):
    task = {
        "id": "worker-evidence-invalid-test",
        "instruction": "run one bounded test",
        "allowed_paths": ["tests/test_one.py"],
    }
    base_sha = "a" * 40
    monkeypatch.setattr(loop, "_git_head", lambda: base_sha)

    def fake_popen(cmd, cwd, env, text, start_new_session, **kwargs):
        Path(env["AUTONOMOUS_SUMMARY_PATH"]).write_text(json.dumps({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "FAIL",
            "exit_code": 84,
            "base_sha": base_sha,
            "produced_sha": base_sha,
            "task_id": task["id"],
            "run_nonce": env["AUTONOMOUS_RUN_NONCE"],
        }), encoding="utf-8")
        return _FakeProcess(env, lambda _: None, returncode=84)

    monkeypatch.setattr(loop.subprocess, "Popen", fake_popen)
    result = loop.run_task(task, 1, tmp_path / "stop", summary_dir=tmp_path)

    assert result["failure_reason"] == "goal_worker_candidate_evidence_invalid"
    assert result["failure_code"] == "invalid_failure_code_evidence"


def test_registered_catalog_rejects_mutated_base_in_existing_task_path(tmp_path, monkeypatch):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    test_path = next(
        allowed_test for source_path, allowed_test in TARGETS
        if source_path == "core/obsidian.py"
    )
    sha = "1" * 40
    _run_local_policy_catalog_fixture(
        tmp_path, monkeypatch, sha, task_id=task_id, test_path=test_path,
        task_already_registered=True,
    )
    catalog_path = loop.POLICY_ADMISSION_CATALOG_PATH
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["tasks"][0]["instruction"] = "mutated existing base task"
    catalog_bytes = json.dumps(catalog, ensure_ascii=False, sort_keys=True, indent=2).encode()
    catalog_path.write_bytes(catalog_bytes)
    report_path = loop.POLICY_ADMISSION_REPORT_PATH
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["admitted_catalog_sha256"] = hashlib.sha256(catalog_bytes).hexdigest()
    report_path.write_text(json.dumps(report), encoding="utf-8")

    with pytest.raises(ValueError, match="run_local_policy_catalog_base_mismatch"):
        loop._load_registered_catalog(sha)


def test_registered_catalog_rejects_duplicate_existing_task_id(tmp_path, monkeypatch):
    from scripts.autonomous_task_target_allowlist import TARGETS

    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    test_path = next(
        allowed_test for source_path, allowed_test in TARGETS
        if source_path == "core/obsidian.py"
    )
    sha = "2" * 40
    _run_local_policy_catalog_fixture(
        tmp_path, monkeypatch, sha, task_id=task_id, test_path=test_path,
        task_already_registered=True,
    )
    catalog_path = loop.POLICY_ADMISSION_CATALOG_PATH
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["tasks"].append(dict(catalog["tasks"][-1]))
    catalog_bytes = json.dumps(catalog, ensure_ascii=False, sort_keys=True, indent=2).encode()
    catalog_path.write_bytes(catalog_bytes)
    report_path = loop.POLICY_ADMISSION_REPORT_PATH
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["admitted_catalog_sha256"] = hashlib.sha256(catalog_bytes).hexdigest()
    report_path.write_text(json.dumps(report), encoding="utf-8")

    with pytest.raises(ValueError, match="run_local_policy_task_definition_invalid"):
        loop._load_registered_catalog(sha)


def _verified_pending_review_fixture():
    base_sha = "a" * 40
    candidate_sha = "b" * 40
    verification = {
        "status": "VERIFIED_PENDING_REVIEW",
        "candidate_sha": candidate_sha,
        "candidate_branch": "rea-candidate/987",
        "verification_run_id": 987,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    row = {
        "task_id": "task-a",
        "status": "BLOCKED",
        "failure_reason": "rea_artifact_hold",
        "finalization_state": "FINALIZED_PENDING_REVIEW",
        "review_state": "HUMAN_REVIEW_REQUIRED",
        "task_completed": False,
        "base_sha": base_sha,
        "produced_sha": candidate_sha,
        "independent_verification": verification,
        "recovery_ai": {
            "status": "BLOCKED",
            "verified": False,
            "independent_verification": verification,
        },
    }
    reconciliation = {
        "status": "VERIFIED_PENDING_REVIEW",
        "reason_code": "independent_verification_passed_human_review_required",
        "task_id": "task-a",
        "base_sha": base_sha,
        "produced_sha": candidate_sha,
        "candidate_branch": "rea-candidate/987",
        "verification_run_id": 987,
        "task_completed": False,
        "completion_authorized": False,
        "human_review_required": True,
        "recovery_ai_status": "BLOCKED",
        "recovery_ai_hold_preserved": True,
        "control_tower_stop_preserved": True,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    return row, reconciliation


def test_verified_pending_review_requires_exact_task_and_candidate_evidence():
    row, reconciliation = _verified_pending_review_fixture()
    assert loop.is_verified_pending_review([row], reconciliation) is True

    bad = dict(reconciliation, produced_sha="c" * 40)
    assert loop.is_verified_pending_review([row], bad) is False
    assert loop.is_verified_pending_review([row, row], reconciliation) is False


def test_final_outcome_reports_verified_pending_review_without_task_completion():
    assert loop.classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="skipped",
        state_outcome="success",
        sheets_outcome="success",
        recovery_outcome="success",
        verified_pending_review=True,
    ) == ("VERIFIED_PENDING_REVIEW", "exact_sha_verification_passed_review_required")


def test_verified_pending_review_does_not_mask_failed_persistence_or_ledger():
    assert loop.classify_final_outcome(
        ["BLOCKED"],
        loop_outcome="success",
        publish_outcome="skipped",
        state_outcome="failure",
        sheets_outcome="success",
        recovery_outcome="success",
        verified_pending_review=True,
    ) == ("BLOCKED", "verified_pending_review_post_run_gate_mismatch")

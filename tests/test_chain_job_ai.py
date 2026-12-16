from __future__ import annotations

import json
from pathlib import Path

from scripts.chain_job_ai import decide


BASE_SHA = "b" * 40
SHA = "a" * 40
EVIDENCE_HASH = "c" * 64


def _evidence(tmp_path: Path, rows, completed=None):
    root = tmp_path / "evidence"
    root.mkdir()
    (root / "minimal-autonomous-loop.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    (root / "autonomous-loop-state.json").write_text(
        json.dumps({"completed": completed if completed is not None else [r["task_id"] for r in rows]}),
        encoding="utf-8",
    )
    return root


def _row(
    task_id="task-one", *, status="PASS", exit_code=0, recorded=True,
    allowed=True, rea_status="PASS", rea_tests="PASS", stop_state="INACTIVE",
    hold_state="CLEAR",
):
    return {
        "task_id": task_id,
        "status": status,
        "exit_code": exit_code,
        "base_sha": BASE_SHA,
        "produced_sha": SHA,
        "rea_artifact": {
            "base_sha": BASE_SHA,
            "task_id": task_id,
            "head_sha": SHA,
            "evidence_sha256": EVIDENCE_HASH,
            "independent_verification": {
                "reason_code": "independent_pytest_passed",
                "verified_sha": SHA,
                "verification_run_id": 98765,
            },
            "status": rea_status,
            "tests": rea_tests,
            "diff_scan": "PASS",
            "stop_state": stop_state,
            "hold_state": hold_state,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        },
        "control_tower": {
            "recorded": recorded,
            "orchestration": {"allow_continue": allowed},
        },
    }


def test_chain_job_ai_continues_only_after_single_task_rea_and_durable_pass(tmp_path):
    evidence = _evidence(tmp_path, [_row()])
    result = decide(evidence, "Distributed Loop (continuation_depth=1)", "success")
    assert result["decision"] == "CONTINUE"
    assert result["next_depth"] == 2
    assert result["verified_task_ids"] == ["task-one"]
    assert result["permissions"]["execute_task"] is False
    assert result["permissions"]["clear_hold"] is False
    assert result["permissions"]["merge"] is False
    assert result["permissions"]["deploy"] is False


def test_chain_job_ai_stops_on_no_change_to_prevent_no_progress_chain(tmp_path):
    evidence = _evidence(tmp_path, [_row(status="NO_CHANGE")])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "task_status_not_verified_pass"


def test_chain_job_ai_stops_on_blocked_or_failed_task(tmp_path):
    evidence = _evidence(tmp_path, [_row(status="BLOCKED", exit_code=79)])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "task_status_not_verified_pass"


def test_chain_job_ai_requires_control_tower_approval(tmp_path):
    evidence = _evidence(tmp_path, [_row(allowed=False)])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "control_tower_denied_continue"


def test_chain_job_ai_requires_durable_completion(tmp_path):
    evidence = _evidence(tmp_path, [_row()], completed=[])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "durable_completion_not_confirmed"


def test_chain_job_ai_stops_after_three_total_cycles(tmp_path):
    evidence = _evidence(tmp_path, [_row()])
    result = decide(evidence, "Distributed Loop (continuation_depth=2)", "success")
    assert result["reason"] == "bounded_depth_limit"


def test_chain_job_ai_rejects_cycle_limit_above_three(tmp_path):
    evidence = _evidence(tmp_path, [_row()])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success", max_cycles=4)
    assert result["reason"] == "invalid_depth_limit"


def test_chain_job_ai_requires_explicit_rea_pass(tmp_path):
    evidence = _evidence(tmp_path, [_row(rea_status="VERIFIED_PENDING_REVIEW")])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_artifact_not_verified_pass"


def test_chain_job_ai_rejects_rea_identity_mismatch(tmp_path):
    row = _row()
    row["rea_artifact"]["head_sha"] = "b" * 40
    evidence = _evidence(tmp_path, [row])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_artifact_identity_mismatch"


def test_chain_job_ai_rejects_rea_base_sha_mismatch(tmp_path):
    row = _row()
    row["rea_artifact"]["base_sha"] = "d" * 40
    evidence = _evidence(tmp_path, [row])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_artifact_identity_mismatch"


def test_chain_job_ai_requires_rea_evidence_hash(tmp_path):
    row = _row()
    row["rea_artifact"]["evidence_sha256"] = "bad"
    evidence = _evidence(tmp_path, [row])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_artifact_identity_mismatch"


def test_chain_job_ai_requires_independent_tests_and_diff_scan(tmp_path):
    row = _row()
    row["rea_artifact"]["tests"] = "NOT_RUN"
    evidence = _evidence(tmp_path, [row])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_independent_tests_or_diff_not_pass"


def test_chain_job_ai_requires_exact_independent_verifier_run(tmp_path):
    row = _row()
    row["rea_artifact"]["independent_verification"]["verification_run_id"] = None
    evidence = _evidence(tmp_path, [row])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_independent_tests_or_diff_not_pass"


def test_chain_job_ai_rejects_independent_verifier_sha_mismatch(tmp_path):
    row = _row()
    row["rea_artifact"]["independent_verification"]["verified_sha"] = "d" * 40
    evidence = _evidence(tmp_path, [row])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_independent_tests_or_diff_not_pass"


def test_chain_job_ai_stops_when_stop_or_hold_not_clear(tmp_path):
    evidence = _evidence(tmp_path, [_row(hold_state="HOLD")])
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["reason"] == "rea_stop_or_hold_not_clear"


def test_chain_job_ai_honors_kill_switch_and_missing_evidence(tmp_path):
    assert decide(tmp_path, "continuation_depth=0", "success", kill_switch="true")["reason"] == "kill_switch_enabled"
    assert decide(tmp_path, "continuation_depth=0", "success", evidence_download_outcome="failure")["reason"] == "missing_or_unreadable_artifact"


def test_chain_job_ai_rejects_ambiguous_artifacts(tmp_path):
    evidence = _evidence(tmp_path, [_row()])
    duplicate = evidence / "nested"
    duplicate.mkdir()
    (duplicate / "minimal-autonomous-loop.jsonl").write_text(json.dumps(_row()) + "\n")
    result = decide(evidence, "continuation_depth=0", "success")
    assert result["reason"] == "missing_or_ambiguous_evidence"


def test_chain_job_ai_rejects_more_than_one_task_per_cycle(tmp_path):
    rows = [_row("task-one"), _row("task-two")]
    evidence = _evidence(tmp_path, rows)
    result = decide(evidence, "Distributed Loop (continuation_depth=0)", "success")
    assert result["decision"] == "STOP"
    assert result["continue"] is False
    assert result["reason"] == "exactly_one_task_required"

import json

from core.control_tower_evidence import correlate_loop_evidence


REPOSITORY = "nonkun12/line-bot"
SHA = "a" * 40
SCHEDULER_ID = 100
CHILD_ID = 200


def scheduler_run():
    return {
        "id": SCHEDULER_ID,
        "path": ".github/workflows/distributed-loop-v3-30m-scheduler.yml",
        "head_branch": "main",
        "repository": {"full_name": REPOSITORY},
    }


def scheduler_artifacts():
    return {
        f"scheduler-decision-{SCHEDULER_ID}-1/scheduler-decision.json": json.dumps({
            "scheduler_run_id": str(SCHEDULER_ID),
            "request_id": str(SCHEDULER_ID),
            "decision": "DISPATCHED",
            "child_loop_run_id": str(CHILD_ID),
            "head_sha": SHA,
        })
    }


def child_run():
    return {
        "id": CHILD_ID,
        "path": ".github/workflows/distributed-autonomous-loop.yml",
        "head_branch": "main",
        "event": "workflow_dispatch",
        "head_sha": SHA,
        "run_attempt": 1,
        "name": f"Distributed Loop (policy_dispatch=30m_scheduler, request_id={SCHEDULER_ID})",
        "repository": {"full_name": REPOSITORY},
    }


def child_artifacts(action="HOLD", status="FAIL", rea_line="- REA独立検証: NOT_RUN (candidate_not_published)"):
    row = {
        "task_id": "sample-task",
        "status": status,
        "exit_code": 1 if status == "FAIL" else 0,
        "base_sha": SHA,
        "recovery_ai": {
            "recorded": True,
            "decision": {"action": action, "reason": "non_repairable_failure", "task_id": "sample-task"},
        },
    }
    return {
        "__artifact_name__": f"minimal-autonomous-loop-{CHILD_ID}-1",
        "minimal-autonomous-loop.jsonl": json.dumps(row) + "\n",
        "distributed-final-report.txt": rea_line + "\n",
    }


def test_correlates_scheduler_child_task_recovery_hold_and_not_run_rea():
    result = correlate_loop_evidence(
        scheduler_run(), scheduler_artifacts(), child_run(), child_artifacts(),
        repository=REPOSITORY,
    )
    assert result == {
        "status": "FAIL",
        "scheduler_run_id": SCHEDULER_ID,
        "child_run_id": CHILD_ID,
        "task_id": "sample-task",
        "task_status": "FAIL",
        "recovery_status": "HOLD",
        "rea_status": "NOT_RUN (candidate_not_published)",
        "reason": "correlated",
    }


def test_repair_once_requires_exact_recovery_run_link():
    recovery_run = {
        "id": 300,
        "path": ".github/workflows/distributed-loop-auto-recovery.yml",
        "head_branch": "main",
        "event": "workflow_dispatch",
        "name": f"Bounded Recovery AI (source_run_id={CHILD_ID})",
    }
    result = correlate_loop_evidence(
        scheduler_run(), scheduler_artifacts(), child_run(),
        child_artifacts(action="REPAIR_ONCE"),
        [recovery_run], repository=REPOSITORY,
    )
    assert result["recovery_status"] == "DISPATCHED:300"


def test_missing_task_artifact_is_unknown_not_healthy():
    result = correlate_loop_evidence(
        scheduler_run(), scheduler_artifacts(), child_run(), {},
        repository=REPOSITORY,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason"] == "child_task_artifact_missing"


def test_mismatched_child_run_sha_fails_closed():
    run = child_run()
    run["head_sha"] = "b" * 40
    result = correlate_loop_evidence(
        scheduler_run(), scheduler_artifacts(), run, child_artifacts(),
        repository=REPOSITORY,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason"] == "child_run_identity_mismatch"


def test_wrong_scheduler_request_id_fails_closed():
    artifacts = scheduler_artifacts()
    key = next(iter(artifacts))
    data = json.loads(artifacts[key])
    data["request_id"] = "999"
    artifacts[key] = json.dumps(data)
    result = correlate_loop_evidence(
        scheduler_run(), artifacts, child_run(), child_artifacts(),
        repository=REPOSITORY,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason"] == "scheduler_decision_identity_invalid"


def test_malformed_task_jsonl_fails_closed():
    artifacts = child_artifacts()
    artifacts[f"minimal-autonomous-loop-{CHILD_ID}-1"] = "{broken json}\n"
    result = correlate_loop_evidence(
        scheduler_run(), scheduler_artifacts(), child_run(), artifacts,
        repository=REPOSITORY,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason"] != "correlated"



def test_missing_child_run_attempt_fails_closed():
    run = child_run()
    run.pop("run_attempt")
    result = correlate_loop_evidence(
        scheduler_run(), scheduler_artifacts(), run, child_artifacts(),
        repository=REPOSITORY,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason"] == "child_run_identity_mismatch"


def test_wrong_attempt_artifact_name_fails_closed():
    artifacts = child_artifacts()
    artifacts["__artifact_name__"] = f"minimal-autonomous-loop-{CHILD_ID}-2"
    result = correlate_loop_evidence(
        scheduler_run(), scheduler_artifacts(), child_run(), artifacts,
        repository=REPOSITORY,
    )
    assert result["status"] == "UNKNOWN"
    assert result["reason"] == "child_task_artifact_identity_mismatch"

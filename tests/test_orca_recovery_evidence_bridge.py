import copy

import pytest

from scripts.orca_recovery_evidence_bridge import (
    RecoveryEvidenceBridgeError,
    build_recovery_hold,
)


def _evidence():
    receipt = {
        "task_id": "task-1", "lease_id": "lease-1", "status": "failed",
        "attempt": 1, "source_run_id": "700001", "source_run_attempt": 2,
        "base_sha": "a" * 40, "evidence_sha256": "b" * 64,
        "recovery_ai_hold": {
            "decision": "HOLD", "reason_code": "worker_failure_receipt",
            "fingerprint": "b" * 64, "requires_human": True,
            "retry_authorized": False, "resume_authorized": False,
            "hold_clear_authorized": False, "execution_authorized": False,
            "patch_authorized": False, "merge_deploy_authorized": False,
        },
    }
    return {
        "schema_version": 1,
        "source": {
            "repository": "nonkun12/line-bot", "run_id": "700001",
            "run_attempt": 2,
            "workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
            "base_sha": "a" * 40,
        },
        "queue": {
            "branch": "orca-state", "path": "state/multi-lease-queue.json",
            "ref_sha": "c" * 40, "revision": 19,
        },
        "results": [receipt],
        "execution_authorized": False, "retry_authorized": False,
        "hold_clear_authorized": False, "patch_authorized": False,
        "merge_deploy_authorized": False,
    }


def test_bridge_converts_exact_failed_receipt_to_read_only_recovery_hold():
    result = build_recovery_hold(
        _evidence(), repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "REVIEW_REQUIRED"
    assert result["failed_receipts"][0]["task_id"] == "task-1"
    assert result["requires_human"] is True
    for key in ("retry_authorized", "resume_authorized", "hold_clear_authorized",
                "execution_authorized", "patch_authorized", "merge_deploy_authorized"):
        assert result[key] is False


@pytest.mark.parametrize("field,value", [
    ("run_id", "700002"), ("run_attempt", 3), ("base_sha", "d" * 40),
])
def test_bridge_rejects_source_run_mismatch(field, value):
    evidence = _evidence()
    evidence["source"][field] = value
    with pytest.raises(RecoveryEvidenceBridgeError):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40,
        )


def test_bridge_accepts_exact_three_worker_workflow_provenance():
    evidence = _evidence()
    evidence["source"]["workflow"] = ".github/workflows/orca-three-worker-goal-runtime.yml"
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "REVIEW_REQUIRED"


def test_bridge_rejects_failed_receipt_without_conservative_hold():
    evidence = _evidence()
    evidence["results"][0]["recovery_ai_hold"]["retry_authorized"] = True
    with pytest.raises(RecoveryEvidenceBridgeError, match="multi_lease_failure_hold_invalid"):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40,
        )


def test_bridge_reports_no_failure_for_completed_receipt():
    evidence = _evidence()
    evidence["results"][0]["status"] = "completed"
    evidence["results"][0].pop("recovery_ai_hold")
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
    )
    assert result["status"] == "NO_FAILURE_RECEIPTS"
    assert result["failed_receipts"] == []



def _authoritative_queue(evidence):
    return {
        "schema_version": 1, "revision": evidence["queue"]["revision"],
        "global_hold": False, "emergency_stop": False,
        "tasks": [], "leases": {},
        "results": copy.deepcopy(evidence["results"]),
    }


def test_bridge_matches_receipt_to_exact_authoritative_queue_snapshot():
    evidence = _evidence()
    result = build_recovery_hold(
        evidence, repository="nonkun12/line-bot", run_id="700001",
        run_attempt=2, source_sha="a" * 40,
        queue_state=_authoritative_queue(evidence),
    )
    assert result["status"] == "REVIEW_REQUIRED"


def test_bridge_rejects_queue_snapshot_with_missing_receipt():
    evidence = _evidence()
    queue_state = _authoritative_queue(evidence)
    queue_state["results"] = []
    with pytest.raises(RecoveryEvidenceBridgeError, match="multi_lease_receipt_not_in_authoritative_queue"):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40, queue_state=queue_state,
        )


def test_bridge_rejects_queue_snapshot_revision_mismatch():
    evidence = _evidence()
    queue_state = _authoritative_queue(evidence)
    queue_state["revision"] += 1
    with pytest.raises(RecoveryEvidenceBridgeError, match="multi_lease_queue_revision_mismatch"):
        build_recovery_hold(
            evidence, repository="nonkun12/line-bot", run_id="700001",
            run_attempt=2, source_sha="a" * 40, queue_state=queue_state,
        )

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
            "workflow": ".github/workflows/distributed-autonomous-loop.yml",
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

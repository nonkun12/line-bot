import json
from pathlib import Path

import pytest

from scripts.persist_multi_lease_failure_hold import (
    MultiLeaseFailureHoldError,
    persist_multi_lease_failure_holds,
)


RUN = "700001"
ATTEMPT = 2
BASE = "a" * 40
LEASE = "b" * 64
DIGEST = "c" * 64
WORKFLOW_REF = "nonkun12/line-bot/.github/workflows/distributed-autonomous-loop.yml@refs/heads/main"


def _fixture(tmp_path: Path):
    durable = tmp_path / "durable.json"
    local = tmp_path / "local-recovery.json"
    runtime = tmp_path / "runtime.json"
    receipts = tmp_path / "receipts.json"
    durable.write_text(json.dumps({
        "version": 1,
        "completed": ["previous-task"],
        "recovery_ai": {"schema_version": 1, "checkpoint": None, "tasks": {}},
    }), encoding="utf-8")
    local.write_text(json.dumps({
        "schema_version": 1, "checkpoint": None, "tasks": {},
    }), encoding="utf-8")
    runtime.write_text(json.dumps({
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "claimed": 1,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
        "workers": {
            "task-worker-1": {
                "status": "FAILED",
                "lease_id": LEASE,
                "failure_reason_code": "provider_local_model_error",
            }
        },
    }), encoding="utf-8")
    receipts.write_text(json.dumps({"results": [{
        "lease_id": LEASE,
        "task_id": "task-worker-1",
        "status": "failed",
        "source_run_id": RUN,
        "source_run_attempt": ATTEMPT,
        "run_id": RUN + ":1",
        "base_sha": BASE,
        "evidence_sha256": DIGEST,
    }]}), encoding="utf-8")
    return durable, local, runtime, receipts


def _call(paths, *, verify_only=False, source_run_id=RUN):
    durable, local, runtime, receipts = paths
    return persist_multi_lease_failure_holds(
        durable_state_path=durable,
        local_recovery_state_path=local,
        runtime_path=runtime,
        receipts_path=receipts,
        source_run_id=source_run_id,
        source_run_attempt=ATTEMPT,
        source_workflow_ref=WORKFLOW_REF,
        base_sha=BASE,
        verify_only=verify_only,
    )


def test_persists_exact_multi_lease_failure_as_human_review_hold(tmp_path):
    paths = _fixture(tmp_path)
    rows = _call(paths)
    durable, local, _, _ = paths
    saved = json.loads(durable.read_text(encoding="utf-8"))
    record = saved["recovery_ai"]["tasks"]["task-worker-1"]
    assert rows[0]["status"] == "PERSISTED_HOLD"
    assert record["held"] is True
    assert record["last_decision_action"] == "HOLD"
    assert record["failure_provenance"]["source_run_id"] == int(RUN)
    assert record["failure_provenance"]["source_run_attempt"] == ATTEMPT
    assert record["failure_provenance"]["base_sha"] == BASE
    assert saved["completed"] == ["previous-task"]
    assert _call(paths, verify_only=True)[0]["status"] == "VERIFIED_HOLD"


def test_rejects_receipt_from_another_run_without_durable_mutation(tmp_path):
    paths = _fixture(tmp_path)
    _call(paths, source_run_id="700002")
    durable, local, _, _ = paths
    assert json.loads(durable.read_text(encoding="utf-8"))["recovery_ai"]["tasks"] == {}
    assert json.loads(local.read_text(encoding="utf-8"))["tasks"] == {}


def test_rejects_missing_terminal_receipt_without_durable_mutation(tmp_path):
    paths = _fixture(tmp_path)
    paths[3].write_text(json.dumps({"results": []}), encoding="utf-8")
    with pytest.raises(MultiLeaseFailureHoldError, match="receipt"):
        _call(paths)
    assert json.loads(paths[0].read_text(encoding="utf-8"))["recovery_ai"]["tasks"] == {}
    assert json.loads(paths[1].read_text(encoding="utf-8"))["tasks"] == {}


def test_rejects_non_allowlisted_failure_code(tmp_path):
    paths = _fixture(tmp_path)
    runtime = json.loads(paths[2].read_text(encoding="utf-8"))
    runtime["workers"]["task-worker-1"]["failure_reason_code"] = "arbitrary exception text"
    paths[2].write_text(json.dumps(runtime), encoding="utf-8")
    with pytest.raises(MultiLeaseFailureHoldError, match="allowlisted"):
        _call(paths)
    assert json.loads(paths[0].read_text(encoding="utf-8"))["recovery_ai"]["tasks"] == {}

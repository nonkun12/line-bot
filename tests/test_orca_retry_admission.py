import json
from datetime import datetime, timedelta, timezone

import pytest

from scripts.orca_retry_admission import preflight_retry_admission


NOW = datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc)
IDENTITY = {
    "repository": "nonkun12/line-bot",
    "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
    "source_run_id": "50930000000",
    "source_run_attempt": 2,
    "source_run_sha": "a" * 40,
    "task_id": "failed-task",
    "worker_run_id": "50930000000:1",
    "lease_id": "b" * 64,
    "queue_evidence_sha256": "c" * 64,
}


def _write_readback(path, *, updated_at=None, binding=None):
    record = {
        "held": True,
        "last_decision_action": "HOLD",
        "requires_human": True,
        "source_failure_evidence": binding or {
            "schema_version": 1,
            "repository": IDENTITY["repository"],
            "source_workflow_path": IDENTITY["source_workflow_path"],
            "source_run_id": IDENTITY["source_run_id"],
            "source_run_attempt": IDENTITY["source_run_attempt"],
            "source_run_sha": IDENTITY["source_run_sha"],
            "task_id": IDENTITY["task_id"],
            "worker_run_id": IDENTITY["worker_run_id"],
            "lease_id": IDENTITY["lease_id"],
            "queue_evidence_sha256": IDENTITY["queue_evidence_sha256"],
        },
    }
    path.write_text(json.dumps({
        "recovery_ai": {
            "state_updated_at": updated_at or NOW.isoformat(),
            "tasks": {IDENTITY["task_id"]: record},
        }
    }), encoding="utf-8")


def _verifier(**kwargs):
    assert kwargs["repository"] == IDENTITY["repository"]
    assert kwargs["worker_run_id"] == IDENTITY["worker_run_id"]
    return {
        "source_repository": IDENTITY["repository"],
        "source_run_id": int(IDENTITY["source_run_id"]),
        "source_run_attempt": IDENTITY["source_run_attempt"],
        "source_run_sha": IDENTITY["source_run_sha"],
        "source_workflow_path": IDENTITY["source_workflow_path"],
        "lease_id": IDENTITY["lease_id"],
        "queue_evidence_sha256": IDENTITY["queue_evidence_sha256"],
        "task_ids": [IDENTITY["task_id"]],
    }


def test_verified_evidence_is_read_only_and_does_not_authorize_retry(tmp_path):
    path = tmp_path / "readback.json"
    _write_readback(path)

    result = preflight_retry_admission(
        path, identity=IDENTITY, verifier=_verifier, now=NOW
    )

    assert result["status"] == "VERIFIED_FOR_REVIEW"
    assert result["retry_authorized"] is False
    assert result["dispatch_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False


@pytest.mark.parametrize(("timestamp", "reason"), [
    ((NOW - timedelta(minutes=31)).isoformat(), "recovery_readback_stale"),
    ((NOW + timedelta(seconds=121)).isoformat(), "recovery_readback_from_future"),
    ("2026-12-22T02:00:00", "recovery_timestamp_timezone_missing"),
])
def test_rejects_stale_future_and_timezone_less_recovery_readback(tmp_path, timestamp, reason):
    path = tmp_path / "readback.json"
    _write_readback(path, updated_at=timestamp)

    result = preflight_retry_admission(
        path, identity=IDENTITY, verifier=_verifier, now=NOW
    )

    assert result["status"] == "HOLD"
    assert result["reason_code"] == reason
    assert result["retry_authorized"] is False


def test_three_worker_workflow_is_an_explicitly_trusted_source(tmp_path):
    path = tmp_path / "readback.json"
    identity = {**IDENTITY, "source_workflow_path": ".github/workflows/orca-three-worker-goal-runtime.yml"}
    binding = {
        "schema_version": 1,
        "repository": identity["repository"],
        "source_workflow_path": identity["source_workflow_path"],
        "source_run_id": identity["source_run_id"],
        "source_run_attempt": identity["source_run_attempt"],
        "source_run_sha": identity["source_run_sha"],
        "task_id": identity["task_id"],
        "worker_run_id": identity["worker_run_id"],
        "lease_id": identity["lease_id"],
        "queue_evidence_sha256": identity["queue_evidence_sha256"],
    }
    _write_readback(path, binding=binding)
    result = preflight_retry_admission(path, identity=identity, verifier=_verifier, now=NOW)
    assert result["status"] == "VERIFIED_FOR_REVIEW"


def test_rejects_missing_verifier(tmp_path, monkeypatch):
    path = tmp_path / "readback.json"
    _write_readback(path)
    monkeypatch.setitem(__import__("sys").modules, "scripts.orca_failure_evidence_attestation", None)

    result = preflight_retry_admission(path, identity=IDENTITY, now=NOW)

    assert result["status"] == "HOLD"
    assert result["retry_authorized"] is False


def test_rejects_mixed_task_or_attempt_binding(tmp_path):
    path = tmp_path / "readback.json"
    binding = {
        "schema_version": 1,
        "repository": IDENTITY["repository"],
        "source_workflow_path": IDENTITY["source_workflow_path"],
        "source_run_id": IDENTITY["source_run_id"],
        "source_run_attempt": 1,
        "source_run_sha": IDENTITY["source_run_sha"],
        "task_id": IDENTITY["task_id"],
        "worker_run_id": IDENTITY["worker_run_id"],
        "lease_id": IDENTITY["lease_id"],
        "queue_evidence_sha256": IDENTITY["queue_evidence_sha256"],
    }
    _write_readback(path, binding=binding)

    result = preflight_retry_admission(
        path, identity=IDENTITY, verifier=_verifier, now=NOW
    )

    assert result["status"] == "HOLD"
    assert result["reason_code"] == "durable_source_failure_binding_mismatch"


def test_rejects_attestor_manifest_attempt_mismatch(tmp_path):
    path = tmp_path / "readback.json"
    _write_readback(path)

    def wrong_attempt(**kwargs):
        manifest = _verifier(**kwargs)
        manifest["source_run_attempt"] = 1
        return manifest

    result = preflight_retry_admission(
        path, identity=IDENTITY, verifier=wrong_attempt, now=NOW
    )

    assert result["status"] == "HOLD"
    assert result["reason_code"] == "attestation_source_identity_mismatch"


def test_rejects_verifier_exception(tmp_path):
    path = tmp_path / "readback.json"
    _write_readback(path)

    def unavailable(**kwargs):
        raise RuntimeError("private error text")

    result = preflight_retry_admission(
        path, identity=IDENTITY, verifier=unavailable, now=NOW
    )

    assert result["status"] == "HOLD"
    assert result["reason_code"] == "attestation_verification_failed"

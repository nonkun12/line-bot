from __future__ import annotations

import base64
import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone

import pytest
import scripts.orca_recovery_retry_consumer as consumer
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_recovery_retry_consumer import (
    WORKFLOW_PATH,
    verify_and_consume_for_review,
)
from scripts.orca_signed_retry_admission import build_signed_retry_admission

RUN = "700001"
ATTEMPT = 2
REPO = "nonkun12/line-bot"
BASE = "a" * 40
LEASE = "b" * 64
EVIDENCE = "c" * 64


class FakeStore:
    def __init__(self, state):
        self.state = state
        self.ref_sha = "1" * 40

    def load(self):
        return self.ref_sha, self.state

    def commit(self, *, expected_ref_sha, new_state):
        if expected_ref_sha != self.ref_sha:
            raise RuntimeError("stale_ref")
        if new_state["revision"] != self.state["revision"] + 1:
            raise RuntimeError("revision_not_sequential")
        self.state = new_state
        self.ref_sha = "2" * 40
        return self.ref_sha


def _fixture():
    receipt = {
        "lease_id": LEASE, "task_id": "task-1", "owner": "worker-a",
        "run_id": RUN + ":1", "base_sha": BASE, "status": "failed",
        "source_run_id": RUN, "source_run_attempt": ATTEMPT,
        "evidence_sha256": EVIDENCE, "recorded_at": "2026-12-24T12:00:00Z",
    }
    state = {
        "schema_version": 1, "revision": 2,
        "global_hold": False, "emergency_stop": False,
        "tasks": [{
            "task_id": "task-1", "base_sha": BASE, "status": "failed",
            "attempts": 1, "max_attempts": 3, "active_lease_id": None,
        }],
        "leases": {}, "results": [receipt],
    }
    provenance = {
        "source_run_id": int(RUN), "source_run_attempt": ATTEMPT,
        "source_repository": REPO,
        "source_workflow_ref": REPO + "/" + WORKFLOW_PATH + "@refs/heads/main",
        "base_sha": BASE, "lease_id": LEASE, "failure_reason_sha256": EVIDENCE,
    }
    record = {
        "held": True, "last_decision_action": "HOLD",
        "failure_provenance": provenance, "last_fingerprint": "d" * 64,
    }
    durable = {
        "version": 1,
        "recovery_ai": {
            "schema_version": 1, "checkpoint": None,
            "tasks": {"task-1": record},
            "state_updated_at": "2026-12-24T12:01:00+00:00",
        },
    }
    durable_raw = json.dumps(durable, sort_keys=True, separators=(",", ":")).encode()
    queue_raw = json.dumps({"results": [receipt]}, sort_keys=True).encode()
    archive_buffer = io.BytesIO()
    with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("orca-multi-lease-queue.json", queue_raw)
        archive.writestr("recovery-ai-state-readback.json", durable_raw)
    archive_raw = archive_buffer.getvalue()
    artifact_digest = hashlib.sha256(archive_raw).hexdigest()
    recovery_digest = hashlib.sha256(durable_raw).hexdigest()
    bindings = {
        "source_repository": REPO,
        "source_workflow": WORKFLOW_PATH,
        "source_run_id": RUN,
        "source_run_attempt": ATTEMPT,
        "source_sha": BASE,
        "artifact_sha256": artifact_digest,
        "task_id": "task-1",
        "lease_id": LEASE,
        "queue_revision": state["revision"],
        "recovery_evidence_sha256": recovery_digest,
    }
    private = Ed25519PrivateKey.generate()
    public = {
        "recovery-test-key": base64.b64encode(
            private.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")
    }
    admission = build_signed_retry_admission(
        bindings, private, key_id="recovery-test-key",
        now=datetime(2026, 12, 24, 12, 2, tzinfo=timezone.utc),
        approval_id="approval-1", nonce="nonce-1",
    )
    run = {
        "id": int(RUN), "workflow_id": 123,
        "path": WORKFLOW_PATH + "@refs/heads/main",
        "head_branch": "main", "head_repository": {"full_name": REPO},
        "head_sha": BASE, "status": "completed", "conclusion": "failure",
        "run_attempt": ATTEMPT,
    }
    workflow = {"id": 123}
    artifact = {
        "name": f"minimal-autonomous-loop-{RUN}-{ATTEMPT}",
        "expired": False, "size_in_bytes": len(archive_raw),
        "digest": "sha256:" + artifact_digest,
        "workflow_run": {"id": int(RUN), "head_sha": BASE, "head_branch": "main"},
    }
    return {
        "receipt": receipt, "state": state, "durable_raw": durable_raw,
        "archive_raw": archive_raw, "run": run, "workflow": workflow,
        "artifact": artifact, "admission": admission, "public": public,
        "store": FakeStore(state),
    }


def _consume(fixture, **overrides):
    args = {
        "repository": REPO,
        "source_run_id": RUN,
        "source_run_attempt": ATTEMPT,
        "source_sha": BASE,
        "source_run": fixture["run"],
        "workflow": fixture["workflow"],
        "artifact_metadata": fixture["artifact"],
        "artifact_zip_bytes": fixture["archive_raw"],
        "current_durable_state_bytes": fixture["durable_raw"],
        "admission": fixture["admission"],
        "public_keys": fixture["public"],
        "store": fixture["store"],
        "now": datetime(2026, 12, 24, 12, 2, tzinfo=timezone.utc),
    }
    args.update(overrides)
    return verify_and_consume_for_review(**args)


def test_exact_source_artifact_and_durable_hold_consume_nonce_for_review_only():
    fx = _fixture()
    result = _consume(fx)
    assert result["status"] == "CONSUMED_FOR_REVIEW"
    assert result["nonce_consumed"] is True
    assert fx["store"].state["retry_admission_ledger"]["consumed_nonces"] == ["nonce-1"]
    assert result["retry_authorized"] is False
    assert result["dispatch_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_artifact_byte_tampering_blocks_before_queue_commit():
    fx = _fixture()
    result = _consume(fx, artifact_zip_bytes=fx["archive_raw"] + b"x")
    assert result["status"] == "HOLD"
    assert result["reason_code"] == "source_artifact_bytes_digest_mismatch"
    assert fx["store"].state["revision"] == 2


def test_source_run_attempt_mismatch_blocks_before_queue_commit():
    fx = _fixture()
    run = {**fx["run"], "run_attempt": ATTEMPT + 1}
    result = _consume(fx, source_run=run)
    assert result["status"] == "HOLD"
    assert result["reason_code"] == "source_run_identity_or_failure_state_invalid"
    assert fx["store"].state["revision"] == 2


def test_changed_durable_hold_record_blocks_before_queue_commit():
    fx = _fixture()
    changed = json.loads(fx["durable_raw"])
    changed["recovery_ai"]["tasks"]["task-1"]["last_fingerprint"] = "e" * 64
    raw = json.dumps(changed, sort_keys=True, separators=(",", ":")).encode()
    result = _consume(fx, current_durable_state_bytes=raw)
    assert result["status"] == "HOLD"
    assert result["reason_code"] == "current_durable_failure_hold_changed"
    assert fx["store"].state["revision"] == 2


def test_global_hold_blocks_before_queue_commit():
    fx = _fixture()
    fx["store"].state["global_hold"] = True
    result = _consume(fx)
    assert result["status"] == "HOLD"
    assert result["reason_code"] == "multi_lease_global_hold_or_emergency_stop"
    assert fx["store"].state["revision"] == 2


def test_task_base_sha_mismatch_blocks_before_queue_commit():
    fx = _fixture()
    fx["store"].state["tasks"][0]["base_sha"] = "f" * 40
    result = _consume(fx)
    assert result["status"] == "HOLD"
    assert result["reason_code"] == "current_queue_task_not_retry_eligible"
    assert fx["store"].state["revision"] == 2


def test_prepare_for_signing_returns_verified_bindings_without_consuming_nonce():
    fx = _fixture()
    result = verify_and_consume_for_review(
        repository=REPO,
        source_run_id=RUN,
        source_run_attempt=ATTEMPT,
        source_sha=BASE,
        source_run=fx["run"],
        workflow=fx["workflow"],
        artifact_metadata=fx["artifact"],
        artifact_zip_bytes=fx["archive_raw"],
        current_durable_state_bytes=fx["durable_raw"],
        admission=None,
        public_keys={},
        store=fx["store"],
        task_id_override="task-1",
        lease_id_override=LEASE,
        prepare_only=True,
    )
    assert result["status"] == "VERIFIED_FOR_SIGNING"
    assert result["expected_bindings"]["task_id"] == "task-1"
    assert result["expected_bindings"]["lease_id"] == LEASE
    assert result["expected_bindings"]["queue_revision"] == 2
    assert result["nonce_consumed"] is False
    assert fx["store"].state["revision"] == 2


def test_current_durable_state_reads_verified_git_blob_and_checks_branch_tip(monkeypatch):
    raw = b'{"recovery_ai":{"schema_version":1,"tasks":{}}}'
    blob_sha = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\\0" + raw).hexdigest()
    calls = {"branch": 0}

    def fake_api(repository, token, path):
        if path == "/branches/autonomous-loop-state":
            calls["branch"] += 1
            return {"commit": {"sha": "1" * 40}}
        if path == "/git/commits/" + "1" * 40:
            return {"tree": {"sha": "2" * 40}}
        if path == "/git/trees/" + "2" * 40:
            return {"truncated": False, "tree": [{
                "path": ".autonomous-loop-state.json", "type": "blob", "sha": blob_sha,
            }]}
        if path == "/git/blobs/" + blob_sha:
            return {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii")}
        raise AssertionError("unexpected API path: " + path)

    monkeypatch.setattr(consumer, "_api_json", fake_api)
    assert consumer._current_durable_state(REPO, "token") == raw
    assert calls["branch"] == 2


def test_current_durable_state_rejects_branch_tip_race(monkeypatch):
    raw = b'{"recovery_ai":{"schema_version":1,"tasks":{}}}'
    blob_sha = hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\\0" + raw).hexdigest()
    calls = {"branch": 0}

    def fake_api(repository, token, path):
        if path == "/branches/autonomous-loop-state":
            calls["branch"] += 1
            sha = "1" * 40 if calls["branch"] == 1 else "3" * 40
            return {"commit": {"sha": sha}}
        if path == "/git/commits/" + "1" * 40:
            return {"tree": {"sha": "2" * 40}}
        if path == "/git/trees/" + "2" * 40:
            return {"truncated": False, "tree": [{
                "path": ".autonomous-loop-state.json", "type": "blob", "sha": blob_sha,
            }]}
        if path == "/git/blobs/" + blob_sha:
            return {"encoding": "base64", "content": base64.b64encode(raw).decode("ascii")}
        raise AssertionError("unexpected API path: " + path)

    monkeypatch.setattr(consumer, "_api_json", fake_api)
    with pytest.raises(consumer.RecoveryRetryConsumerError, match="changed_during_read"):
        consumer._current_durable_state(REPO, "token")

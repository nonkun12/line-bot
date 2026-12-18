from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import canonical_payload
from scripts.orca_worker_admission import _canonical, create_worker_proof, verify_worker_proof

BASE = "a" * 40
INSTRUCTION = "Run bounded test task"
PATHS = ["tests/test_example.py"]
LEASE = {"lease_id": "lease-a", "owner": "github-actions:tester:worker-1", "run_id": "run-a"}
CATALOG = {
    "tasks": [
        {
            "id": "task-a",
            "instruction": INSTRUCTION,
            "allowed_paths": PATHS,
            "execution_approved": True,
        }
    ]
}


def _proof(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("GITHUB_SHA", BASE)
    monkeypatch.setenv("GITHUB_RUN_ID", LEASE["run_id"])
    monkeypatch.setenv("GITHUB_ACTOR", "tester")
    now = datetime.now(timezone.utc)
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    approval = {
        "schema_version": 1,
        "approval_id": "approval-a",
        "task_id": "task-a",
        "base_sha": BASE,
        "allowed_paths": PATHS,
        "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
        "issued_at": (now - timedelta(minutes=1)).isoformat(),
        "expires_at": (now + timedelta(minutes=30)).isoformat(),
        "key_id": "test-key",
        "signature": "",
    }
    approval["signature"] = base64.b64encode(
        private.sign(canonical_payload(approval))
    ).decode()
    monkeypatch.setenv(
        "ORCA_APPROVAL_PUBLIC_KEYS_JSON",
        json.dumps({"test-key": base64.b64encode(public).decode()}),
    )
    catalog_bytes = json.dumps(CATALOG, sort_keys=True).encode()
    task = {
        "task_id": "task-a",
        "base_sha": BASE,
        "approval": approval,
        "orca_lease": LEASE,
    }
    key, proof = create_worker_proof(
        task=task,
        instruction=INSTRUCTION,
        allowed_paths=PATHS,
        catalog_bytes=catalog_bytes,
        base_sha=BASE,
    )
    path = tmp_path / "proof.json"
    path.write_text(json.dumps(proof), encoding="utf-8")
    return key, path, [
        {"id": "task-a", "instruction": INSTRUCTION, "allowed_paths": PATHS}
    ], catalog_bytes


def _verify(key, path, queue, catalog_bytes, **expected):
    identity = {
        "expected_lease_id": LEASE["lease_id"],
        "expected_lease_owner": LEASE["owner"],
        "expected_lease_run_id": LEASE["run_id"],
    }
    identity.update(expected)
    return verify_worker_proof(
        proof_path=str(path),
        key=key,
        evidence_sha=BASE,
        queued_tasks=queue,
        catalog_tasks=CATALOG["tasks"],
        catalog_bytes=catalog_bytes,
        **identity,
    )


def test_valid_task_bound_orca_proof_reverifies_ed25519_approval(tmp_path, monkeypatch):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    assert _verify(key, path, queue, catalog_bytes)["id"] == "task-a"


def test_orca_proof_rejects_tampering(tmp_path, monkeypatch):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    proof = json.loads(path.read_text())
    proof["payload"]["task_id"] = "task-b"
    path.write_text(json.dumps(proof))
    with pytest.raises(ValueError, match="authentication_failed"):
        _verify(key, path, queue, catalog_bytes)


@pytest.mark.parametrize("change", ["sha", "queue", "catalog"])
def test_orca_proof_rejects_scope_mismatch(tmp_path, monkeypatch, change):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    if change == "sha":
        with pytest.raises(ValueError):
            verify_worker_proof(
                proof_path=str(path),
                key=key,
                evidence_sha="b" * 40,
                queued_tasks=queue,
                catalog_tasks=CATALOG["tasks"],
                catalog_bytes=catalog_bytes,
                expected_lease_id=LEASE["lease_id"],
                expected_lease_owner=LEASE["owner"],
                expected_lease_run_id=LEASE["run_id"],
            )
    elif change == "queue":
        with pytest.raises(ValueError):
            _verify(
                key, path,
                [{"id": "task-a", "instruction": "changed", "allowed_paths": PATHS}],
                catalog_bytes,
            )
    else:
        with pytest.raises(ValueError):
            _verify(key, path, queue, catalog_bytes + b" ")


@pytest.mark.parametrize(
    ("field", "wrong_value"),
    [
        ("expected_lease_id", "lease-other"),
        ("expected_lease_owner", "github-actions:other"),
        ("expected_lease_run_id", "run-other"),
    ],
)
def test_orca_proof_rejects_trusted_lease_mismatch(
    tmp_path, monkeypatch, field, wrong_value
):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="lease_binding_mismatch"):
        _verify(key, path, queue, catalog_bytes, **{field: wrong_value})


def test_orca_proof_rejects_replay_from_another_workflow_run(tmp_path, monkeypatch):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    monkeypatch.setenv("GITHUB_RUN_ID", "run-replay")
    with pytest.raises(ValueError, match="workflow_identity_mismatch"):
        _verify(key, path, queue, catalog_bytes)


def test_orca_proof_rejects_another_workflow_actor(tmp_path, monkeypatch):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    monkeypatch.setenv("GITHUB_ACTOR", "other-actor")
    with pytest.raises(ValueError, match="workflow_identity_mismatch"):
        _verify(key, path, queue, catalog_bytes)


def test_orca_proof_rejects_missing_trusted_lease_identity(tmp_path, monkeypatch):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match="lease_binding_mismatch"):
        _verify(key, path, queue, catalog_bytes, expected_lease_id="")


def test_orca_proof_rejects_invalid_signature_even_with_valid_local_mac(
    tmp_path, monkeypatch
):
    key, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    proof = json.loads(path.read_text())
    proof["payload"]["approval"]["signature"] = base64.b64encode(b"x" * 64).decode()
    proof["payload"]["approval_sha256"] = hashlib.sha256(
        _canonical(proof["payload"]["approval"])
    ).hexdigest()
    proof["mac"] = hmac.new(
        bytes.fromhex(key), _canonical(proof["payload"]), hashlib.sha256
    ).hexdigest()
    path.write_text(json.dumps(proof))
    with pytest.raises(ValueError, match="ed25519_approval_invalid"):
        _verify(key, path, queue, catalog_bytes)


def test_orca_proof_rejects_missing_key(tmp_path, monkeypatch):
    _, path, queue, catalog_bytes = _proof(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        _verify("", path, queue, catalog_bytes)

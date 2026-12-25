import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts import run_minimal_autonomous_loop as runtime
from scripts.orca_task_approval_signer import build_signed_task_approval


def _admission_fixture(tmp_path, monkeypatch):
    base_sha = "1" * 40
    parent = {
        "id": "parent-test-task",
        "instruction": "Run the bounded parent regression test.",
        "allowed_paths": ["tests/test_parent.py"],
        "execution_approved": True,
        "repair_approved": False,
    }
    run_id, attempt = "123", "1"
    child_id = f"{parent['id']}-r{run_id}a{attempt}"
    source_lease = "a" * 64
    source_evidence = "b" * 64
    hold_evidence = "c" * 64
    queue_ref = "d" * 40
    revision = 9
    lineage = (
        "Recovery lineage (verified evidence; not execution permission): "
        f"parent_task_id={parent['id']}; source_lease_id={source_lease}; "
        f"source_failure_evidence_sha256={source_evidence}; "
        f"recovery_decision_fingerprint={'e' * 64}; "
        f"recovery_hold_evidence_sha256={hold_evidence}; "
        f"source_queue_revision={revision}; source_queue_ref_sha={queue_ref}"
    )
    child = {
        **parent,
        "id": child_id,
        "instruction": parent["instruction"].rstrip() + "\n\n" + lineage,
        "recovery_parent_task_id": parent["id"],
        "recovery_source_lease_id": source_lease,
        "recovery_source_evidence_sha256": source_evidence,
        "recovery_decision_fingerprint": "e" * 64,
        "recovery_evidence_sha256": hold_evidence,
        "recovery_queue_revision": revision,
        "recovery_queue_ref_sha": queue_ref,
        "recovery_requires_human_approval": True,
    }
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    public_keys = {"test-key": base64.b64encode(public).decode("ascii")}
    descriptor = {
        "task_id": child_id,
        "base_sha": base_sha,
        "allowed_paths": child["allowed_paths"],
        "instruction_sha256": hashlib.sha256(child["instruction"].encode()).hexdigest(),
    }
    approval = build_signed_task_approval(
        descriptor, private, key_id="test-key", ttl_seconds=900,
    )
    queue_path = tmp_path / "queue.json"
    queue_path.write_text(json.dumps({"tasks": [{
        "id": child_id,
        "instruction": child["instruction"],
        "allowed_paths": child["allowed_paths"],
        "execution_approved": True,
        "approval": approval,
        "recovery_parent_task_id": parent["id"],
    }]}), encoding="utf-8")
    snapshot_path = tmp_path / "catalog.json"
    snapshot_path.write_text(json.dumps({"tasks": [parent, child]}), encoding="utf-8")
    monkeypatch.setattr(runtime, "QUEUE", queue_path)
    monkeypatch.setattr(runtime, "_git_checked", lambda *args: (0, json.dumps({"tasks": [parent]})))
    monkeypatch.setenv("ORCA_RECOVERY_CHILD_ADMISSION", "true")
    monkeypatch.setenv("AUTONOMOUS_LOOP_TASK_CATALOG", str(snapshot_path))
    monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", json.dumps(public_keys))
    monkeypatch.setenv("GITHUB_RUN_ID", run_id)
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", attempt)
    return base_sha, child, snapshot_path


def test_recovery_child_catalog_requires_exact_signed_child_entry(tmp_path, monkeypatch):
    base_sha, child, _ = _admission_fixture(tmp_path, monkeypatch)

    registered = runtime._load_registered_catalog(base_sha)

    assert len(registered) == 2
    assert registered[-1]["id"] == child["id"]
    assert registered[-1]["execution_approved"] is True
    assert registered[-1]["repair_approved"] is False


def test_recovery_child_catalog_rejects_instruction_tampering(tmp_path, monkeypatch):
    base_sha, child, snapshot = _admission_fixture(tmp_path, monkeypatch)
    payload = json.loads(snapshot.read_text(encoding="utf-8"))
    payload["tasks"][-1]["instruction"] += " altered"
    snapshot.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="recovery_child_definition_mismatch|recovery_child_queue_mismatch|recovery_child_signature_invalid"):
        runtime._load_registered_catalog(base_sha)


def test_recovery_child_catalog_rejects_extra_catalog_entries(tmp_path, monkeypatch):
    base_sha, child, snapshot = _admission_fixture(tmp_path, monkeypatch)
    payload = json.loads(snapshot.read_text(encoding="utf-8"))
    payload["tasks"].append(dict(child, id="unexpected-extra"))
    snapshot.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="recovery_child_catalog_base_mismatch"):
        runtime._load_registered_catalog(base_sha)


def test_recovery_child_catalog_rejects_forged_ed25519_approval(tmp_path, monkeypatch):
    base_sha, child, snapshot = _admission_fixture(tmp_path, monkeypatch)
    queue = json.loads(runtime.QUEUE.read_text(encoding="utf-8"))
    queue["tasks"][0]["approval"]["signature"] = base64.b64encode(b"x" * 64).decode("ascii")
    runtime.QUEUE.write_text(json.dumps(queue), encoding="utf-8")

    with pytest.raises(ValueError, match="recovery_child_signature_invalid"):
        runtime._load_registered_catalog(base_sha)

from datetime import datetime, timezone
import json
import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import verify_ed25519_approval
from scripts.orca_task_approval_signer import (
    TaskApprovalSigningError,
    build_signed_task_approval,
    load_ed25519_private_key,
    write_approval_file,
)


NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
TASK = {
    "task_id": "test-task-1",
    "base_sha": "a" * 40,
    "allowed_paths": ["tests/test_example.py"],
    "instruction_sha256": "b" * 64,
}


def key_pair():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return private, {"test-key": __import__("base64").b64encode(public).decode("ascii")}


def test_generated_approval_verifies_with_existing_verifier():
    private, public_keys = key_pair()
    approval = build_signed_task_approval(
        TASK, private, key_id="test-key", now=NOW, ttl_seconds=600,
        approval_id="approval-test-1",
    )
    assert verify_ed25519_approval(approval, TASK, public_keys, now=NOW) is True


@pytest.mark.parametrize("field,value", [
    ("base_sha", "A" * 40),
    ("instruction_sha256", "not-a-digest"),
    ("allowed_paths", ["scripts/not-allowed.py"]),
    ("allowed_paths", ["tests/../outside.py"]),
])
def test_invalid_task_scope_is_rejected(field, value):
    private, _ = key_pair()
    with pytest.raises(TaskApprovalSigningError):
        build_signed_task_approval(
            {**TASK, field: value}, private, key_id="test-key", now=NOW,
        )


def test_invalid_ttl_and_naive_clock_are_rejected():
    private, _ = key_pair()
    with pytest.raises(TaskApprovalSigningError, match="ttl_seconds_invalid"):
        build_signed_task_approval(TASK, private, key_id="test-key", ttl_seconds=3601, now=NOW)
    with pytest.raises(TaskApprovalSigningError, match="timezone_aware_time_required"):
        build_signed_task_approval(TASK, private, key_id="test-key", now=datetime(2026, 12, 17))


def test_private_key_loader_accepts_raw_key_and_rejects_wrong_length(tmp_path):
    private, _ = key_pair()
    raw = private.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    path = tmp_path / "private.key"
    path.write_bytes(raw)
    assert isinstance(load_ed25519_private_key(path), Ed25519PrivateKey)
    path.write_bytes(b"short")
    with pytest.raises(TaskApprovalSigningError, match="private_key_format_invalid"):
        load_ed25519_private_key(path)


def test_output_is_owner_only_and_never_overwritten(tmp_path):
    private, _ = key_pair()
    approval = build_signed_task_approval(TASK, private, key_id="test-key", now=NOW)
    path = write_approval_file(approval, tmp_path / "nested" / "approval.json")
    assert json.loads(path.read_text()) == approval
    assert os.stat(path).st_mode & 0o777 == 0o600
    with pytest.raises(TaskApprovalSigningError, match="output_already_exists"):
        write_approval_file(approval, path)


def test_default_approval_ttl_covers_recovery_workflow_timeout():
    private, _ = key_pair()
    approval = build_signed_task_approval(TASK, private, key_id="test-key", now=NOW)
    issued = datetime.fromisoformat(approval["issued_at"].replace("Z", "+00:00"))
    expires = datetime.fromisoformat(approval["expires_at"].replace("Z", "+00:00"))
    assert (expires - issued).total_seconds() == 1800

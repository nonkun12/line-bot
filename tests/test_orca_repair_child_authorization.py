from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_repair_child_authorization import (
    RepairChildAuthorizationError,
    build_signed_repair_child_authorization,
    verify_signed_repair_child_authorization,
)


@pytest.fixture
def signing_material():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    import base64
    return private, {"test-key": base64.b64encode(public).decode("ascii")}


@pytest.fixture
def bindings():
    return {
        "parent_task_id": "parent-task",
        "child_task_id": "parent-task-r123a1",
        "base_sha": "a" * 40,
        "allowed_paths": ["tests/test_repair_target.py"],
        "instruction_sha256": "b" * 64,
        "repair_patch_sha256": "c" * 64,
        "source_evidence_sha256": "d" * 64,
        "recovery_evidence_sha256": "e" * 64,
        "queue_ref_sha": "f" * 40,
        "queue_revision": 68,
    }


def test_signed_repair_authorization_is_exact_and_repair_only(signing_material, bindings):
    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(
        bindings, private, key_id="test-key", now=now,
    )

    assert verify_signed_repair_child_authorization(
        approval, bindings, keys, now=now + timedelta(seconds=1),
    ) is True
    assert approval["scope"] == "repair_only"
    assert approval["max_executions"] == 1


@pytest.mark.parametrize("field,value", [
    ("parent_task_id", "different-parent"),
    ("child_task_id", "other-child"),
    ("base_sha", "0" * 40),
    ("allowed_paths", ["scripts/production.py"]),
    ("repair_patch_sha256", "0" * 64),
    ("source_evidence_sha256", "0" * 64),
    ("recovery_evidence_sha256", "0" * 64),
    ("queue_ref_sha", "0" * 40),
    ("queue_revision", 69),
])
def test_signed_repair_authorization_rejects_binding_drift(signing_material, bindings, field, value):
    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(bindings, private, key_id="test-key", now=now)
    changed = dict(bindings)
    changed[field] = value

    with pytest.raises(RepairChildAuthorizationError, match="binding_mismatch|scope_not_test_only|task_identity_invalid|child_lineage_invalid"):
        verify_signed_repair_child_authorization(approval, changed, keys, now=now)


def test_signed_repair_authorization_rejects_windows_path_separators(bindings):
    changed = dict(bindings)
    changed["allowed_paths"] = ["tests\\\\test_repair_target.py"]

    with pytest.raises(RepairChildAuthorizationError, match="scope_not_test_only"):
        from scripts.orca_repair_child_authorization import _validate_bindings
        _validate_bindings(changed)


def test_signed_repair_authorization_expires(signing_material, bindings):
    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(
        bindings, private, key_id="test-key", ttl_seconds=30, now=now,
    )

    with pytest.raises(RepairChildAuthorizationError, match="expired"):
        verify_signed_repair_child_authorization(
            approval, bindings, keys, now=now + timedelta(seconds=31),
        )


def test_signed_repair_authorization_rejects_scope_escalation(signing_material, bindings):
    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(bindings, private, key_id="test-key", now=now)
    approval["scope"] = "resume"

    with pytest.raises(RepairChildAuthorizationError):
        verify_signed_repair_child_authorization(approval, bindings, keys, now=now)

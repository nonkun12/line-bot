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



class FakeRepairAuthorizationStore:
    def __init__(self, state, ref_sha="f" * 40):
        self.state = dict(state)
        self.ref_sha = ref_sha

    def load(self):
        return self.ref_sha, dict(self.state)

    def commit(self, *, expected_ref_sha, new_state):
        from scripts.orca_repair_child_authorization import RepairChildAuthorizationError
        if expected_ref_sha != self.ref_sha:
            raise RepairChildAuthorizationError("fake_cas_conflict")
        if new_state.get("revision") != self.state["revision"] + 1:
            raise RepairChildAuthorizationError("fake_revision_conflict")
        self.state = dict(new_state)
        self.ref_sha = "a" * 40
        return self.ref_sha


def test_repair_authorization_is_consumed_durably_before_execution(signing_material, bindings, monkeypatch):
    from scripts.orca_repair_child_authorization import consume_repair_child_authorization

    monkeypatch.setattr(
        "scripts.orca_repair_child_authorization._validate_parent_recovery_evidence",
        lambda **kwargs: None,
    )
    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(bindings, private, key_id="test-key", now=now)
    store = FakeRepairAuthorizationStore({
        "revision": bindings["queue_revision"],
        "emergency_stop": False,
        "global_hold": False,
        "repair_child_authorizations": [],
    }, ref_sha=bindings["queue_ref_sha"])

    result = consume_repair_child_authorization(
        store=store, authorization=approval, expected=bindings, public_keys=keys,
        now=now + timedelta(seconds=1),
    )

    assert result["status"] == "CONSUMED"
    assert result["execution_authorized"] is True
    assert result["patch_authorized"] is False
    assert store.state["revision"] == bindings["queue_revision"] + 1
    assert store.state["repair_child_authorizations"][0]["nonce"] == approval["nonce"]
    assert store.state["repair_child_receipts"][0]["event"] == "AUTHORIZED"
    assert store.state["repair_child_receipts"][0]["approval_id"] == approval["approval_id"]
    assert store.state["repair_child_receipts"][0]["child_task_id"] == approval["child_task_id"]
    assert store.state["repair_child_receipts"][0]["retry_authorized"] is False


@pytest.mark.parametrize("flag", ["emergency_stop", "global_hold"])
def test_repair_authorization_consumption_rejects_global_safety_holds(signing_material, bindings, flag):
    from scripts.orca_repair_child_authorization import consume_repair_child_authorization

    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(bindings, private, key_id="test-key", now=now)
    state = {
        "revision": bindings["queue_revision"],
        "emergency_stop": False,
        "global_hold": False,
        "repair_child_authorizations": [],
    }
    state[flag] = True
    store = FakeRepairAuthorizationStore(state, ref_sha=bindings["queue_ref_sha"])

    with pytest.raises(RepairChildAuthorizationError, match="stop_or_global_hold"):
        consume_repair_child_authorization(
            store=store, authorization=approval, expected=bindings, public_keys=keys,
            now=now + timedelta(seconds=1),
        )


def test_repair_authorization_consumption_rejects_stale_queue_snapshot(signing_material, bindings):
    from scripts.orca_repair_child_authorization import consume_repair_child_authorization

    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(bindings, private, key_id="test-key", now=now)
    store = FakeRepairAuthorizationStore({
        "revision": bindings["queue_revision"] + 1,
        "emergency_stop": False,
        "global_hold": False,
        "repair_child_authorizations": [],
    }, ref_sha="0" * 40)

    with pytest.raises(RepairChildAuthorizationError, match="snapshot_stale"):
        consume_repair_child_authorization(
            store=store, authorization=approval, expected=bindings, public_keys=keys,
            now=now + timedelta(seconds=1),
        )


def test_repair_authorization_consumption_requires_exact_cas_readback(signing_material, bindings, monkeypatch):
    from scripts.orca_repair_child_authorization import consume_repair_child_authorization

    monkeypatch.setattr(
        "scripts.orca_repair_child_authorization._validate_parent_recovery_evidence",
        lambda **kwargs: None,
    )
    class IncorrectReadbackStore(FakeRepairAuthorizationStore):
        def load(self):
            ref_sha, state = super().load()
            if state.get("repair_child_authorizations"):
                state["revision"] -= 1
            return ref_sha, state

    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(bindings, private, key_id="test-key", now=now)
    store = IncorrectReadbackStore({
        "revision": bindings["queue_revision"],
        "emergency_stop": False,
        "global_hold": False,
        "repair_child_authorizations": [],
    }, ref_sha=bindings["queue_ref_sha"])

    with pytest.raises(RepairChildAuthorizationError, match="consumption_readback_failed"):
        consume_repair_child_authorization(
            store=store, authorization=approval, expected=bindings, public_keys=keys,
            now=now + timedelta(seconds=1),
        )



def test_repair_authorization_rejects_missing_parent_hold_before_consumption(signing_material, bindings):
    from scripts.orca_repair_child_authorization import consume_repair_child_authorization

    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(bindings, private, key_id="test-key", now=now)
    store = FakeRepairAuthorizationStore({
        "revision": bindings["queue_revision"],
        "emergency_stop": False,
        "global_hold": False,
        "tasks": [],
        "results": [],
        "repair_child_authorizations": [],
    }, ref_sha=bindings["queue_ref_sha"])

    with pytest.raises(RepairChildAuthorizationError, match="parent_hold_revalidation_failed"):
        consume_repair_child_authorization(
            store=store, authorization=approval, expected=bindings, public_keys=keys,
            now=now + timedelta(seconds=1),
        )
    assert store.state["revision"] == bindings["queue_revision"]
    assert store.state["repair_child_authorizations"] == []



def test_repair_authorization_rejects_malformed_existing_consumption_marker(
    signing_material, bindings, monkeypatch,
):
    from scripts.orca_repair_child_authorization import consume_repair_child_authorization

    monkeypatch.setattr(
        "scripts.orca_repair_child_authorization._validate_parent_recovery_evidence",
        lambda **kwargs: None,
    )
    private, keys = signing_material
    now = datetime(2026, 12, 25, 12, tzinfo=timezone.utc)
    approval = build_signed_repair_child_authorization(
        bindings, private, key_id="test-key", now=now,
    )
    malformed = {"approval_id": "incomplete-marker"}
    store = FakeRepairAuthorizationStore({
        "revision": bindings["queue_revision"],
        "emergency_stop": False,
        "global_hold": False,
        "repair_child_authorizations": [malformed],
    }, ref_sha=bindings["queue_ref_sha"])

    with pytest.raises(RepairChildAuthorizationError, match="consumption_marker_invalid"):
        consume_repair_child_authorization(
            store=store, authorization=approval, expected=bindings,
            public_keys=keys, now=now + timedelta(seconds=1),
        )
    assert store.state["revision"] == bindings["queue_revision"]
    assert store.state["repair_child_authorizations"] == [malformed]

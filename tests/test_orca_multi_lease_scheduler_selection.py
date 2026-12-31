from __future__ import annotations

import base64
from datetime import datetime, timezone, timedelta

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import canonical_payload
from scripts.orca_multi_lease_scheduler_selection import select_three_task_ids
from scripts.orca_multi_lease_recovery import PARENT_TASK_IDS
from scripts.orca_multi_lease_scheduler_selection import SIGNED_TRIAL_BATCH


def _state(base_sha="a" * 40, *, task_ids=None, global_hold=False, emergency_stop=False, private=None, expired=False):
    private = private or Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    public_keys = {"owner-key": base64.b64encode(public).decode("ascii")}
    issued = datetime.now(timezone.utc) - (timedelta(hours=2) if expired else timedelta())
    expires = issued + timedelta(minutes=30)
    rows = []
    for task_id in task_ids or PARENT_TASK_IDS:
        row = {
            "task_id": task_id,
            "base_sha": base_sha,
            "allowed_paths": ["tests/test_task.py"],
            "instruction_sha256": "c" * 64,
            "status": "queued",
            "attempts": 0,
            "max_attempts": 1,
            "active_lease_id": None,
        }
        approval = {
            "schema_version": 1,
            "approval_id": "approval-" + task_id,
            "task_id": task_id,
            "base_sha": base_sha,
            "allowed_paths": ["tests/test_task.py"],
            "instruction_sha256": "c" * 64,
            "issued_at": issued.isoformat(),
            "expires_at": expires.isoformat(),
            "key_id": "owner-key",
            "signature": "",
        }
        approval["signature"] = base64.b64encode(
            private.sign(canonical_payload(approval))
        ).decode("ascii")
        row["approval"] = approval
        rows.append(row)
    return {
        "state": {
            "schema_version": 1,
            "revision": 1,
            "global_hold": global_hold,
            "emergency_stop": emergency_stop,
            "tasks": rows,
            "leases": {},
            "results": [],
        },
        "public_keys": public_keys,
        "private": private,
    }


def test_selects_exact_three_current_sha_ed25519_verified_tasks_read_only():
    fixture = _state()
    state = fixture["state"]
    selected = select_three_task_ids(
        state, base_sha="a" * 40, public_keys=fixture["public_keys"]
    )
    assert selected is not None
    assert set(selected) == set(PARENT_TASK_IDS)
    assert len(selected) == 3
    assert all(row["status"] == "queued" for row in state["tasks"])


def test_selects_exact_signed_admission_workflow_trial_batch():
    fixture = _state(task_ids=sorted(SIGNED_TRIAL_BATCH))
    selected = select_three_task_ids(
        fixture["state"], base_sha="a" * 40, public_keys=fixture["public_keys"]
    )
    assert selected is not None
    assert set(selected) == set(SIGNED_TRIAL_BATCH)
    assert len(selected) == 3


def test_rejects_stale_sha_partial_batch_and_active_hold():
    stale = _state("b" * 40)
    assert select_three_task_ids(
        stale["state"], base_sha="a" * 40, public_keys=stale["public_keys"]
    ) is None
    partial = _state(task_ids=PARENT_TASK_IDS[:2])
    assert select_three_task_ids(
        partial["state"], base_sha="a" * 40, public_keys=partial["public_keys"]
    ) is None
    held = _state(global_hold=True)
    assert select_three_task_ids(
        held["state"], base_sha="a" * 40, public_keys=held["public_keys"]
    ) is None
    stopped = _state(emergency_stop=True)
    assert select_three_task_ids(
        stopped["state"], base_sha="a" * 40, public_keys=stopped["public_keys"]
    ) is None


def test_rejects_expired_or_mismatched_approval():
    expired = _state(expired=True)
    assert select_three_task_ids(
        expired["state"], base_sha="a" * 40, public_keys=expired["public_keys"]
    ) is None
    mismatched = _state()
    mismatched["state"]["tasks"][0]["approval"]["base_sha"] = "b" * 40
    assert select_three_task_ids(
        mismatched["state"], base_sha="a" * 40, public_keys=mismatched["public_keys"]
    ) is None


def test_selects_exact_signed_trial_recovery_child_batch():
    parents = sorted(SIGNED_TRIAL_BATCH)
    child_ids = [parent + "-r51700000011a1" for parent in parents]
    fixture = _state(task_ids=child_ids)
    selected = select_three_task_ids(
        fixture["state"], base_sha="a" * 40, public_keys=fixture["public_keys"]
    )
    assert selected is not None
    assert set(selected) == set(child_ids)
    assert len(selected) == 3


def test_rejects_ambiguous_multiple_complete_batches():
    fixture = _state()
    state = fixture["state"]
    # Add a second complete recovery-child batch signed by the same test key.
    # The helper must not choose arbitrarily between two eligible batches.
    duplicate_ids = [parent + "-r12345a1" for parent in PARENT_TASK_IDS]
    extra = _state(task_ids=duplicate_ids, private=fixture["private"])
    state["tasks"].extend(extra["state"]["tasks"])
    assert select_three_task_ids(
        state, base_sha="a" * 40, public_keys=fixture["public_keys"]
    ) is None

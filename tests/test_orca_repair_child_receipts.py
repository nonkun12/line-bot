import copy
import hashlib
from datetime import datetime, timezone

import pytest

from scripts.orca_repair_child_receipts import (
    RepairChildReceiptError,
    append_authorized_receipt,
    persist_repair_child_result,
)


AUTH = {
    "approval_id": "approval-123",
    "nonce": "nonce-123",
    "parent_task_id": "parent-task",
    "child_task_id": "parent-task-r123",
    "base_sha": "a" * 40,
    "queue_ref_sha": "b" * 40,
    "queue_revision": 7,
    "source_evidence_sha256": "c" * 64,
    "recovery_evidence_sha256": "d" * 64,
    "repair_patch_sha256": "e" * 64,
    "instruction_sha256": "f" * 64,
    "allowed_paths": ["tests/test_parent.py"],
}


class Store:
    def __init__(self, state):
        self.state = copy.deepcopy(state)
        self.ref = "1" * 40
        self.revision_writes = 0

    def load(self):
        return self.ref, copy.deepcopy(self.state)

    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.ref
        assert new_state["revision"] == self.state["revision"] + 1
        self.state = copy.deepcopy(new_state)
        self.revision_writes += 1
        self.ref = str(self.revision_writes + 1) * 40
        return self.ref


def test_authorized_receipt_is_created_with_one_time_permit():
    state = {"repair_child_receipts": []}
    updated = append_authorized_receipt(
        state, AUTH, now=datetime(2026, 12, 25, 12, tzinfo=timezone.utc),
    )
    assert len(updated["repair_child_receipts"]) == 1
    assert updated["repair_child_receipts"][0]["event"] == "AUTHORIZED"
    assert updated["repair_child_receipts"][0]["parent_task_id"] == AUTH["parent_task_id"]
    assert updated["repair_child_receipts"][0]["hold_clear_authorized"] is False
    with pytest.raises(RepairChildReceiptError, match="replay"):
        append_authorized_receipt(updated, AUTH)


def test_result_receipt_uses_cas_and_readback(monkeypatch):
    import scripts.orca_multi_lease_recovery as recovery
    monkeypatch.setattr(
        recovery, "_failed_parent_evidence",
        lambda state, task_id: {
            "evidence_sha256": AUTH["source_evidence_sha256"],
            "base_sha": AUTH["base_sha"],
        },
    )
    auth = append_authorized_receipt({"revision": 7, "repair_child_receipts": []}, AUTH)
    state = {
        "revision": 8, "repair_child_receipts": auth["repair_child_receipts"],
        "emergency_stop": False, "global_hold": False,
    }
    store = Store(state)
    consumption = {
        "status": "CONSUMED", "approval_id": AUTH["approval_id"],
        "child_task_id": AUTH["child_task_id"], "execution_authorized": True,
        "patch_authorized": False, "retry_authorized": False,
        "resume_authorized": False, "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    execution = {
        "status": "SUCCEEDED", "child_task_id": AUTH["child_task_id"],
        "test_path": AUTH["allowed_paths"][0], "patch_sha256": AUTH["repair_patch_sha256"],
        "changed_paths": AUTH["allowed_paths"], "returncode": 0,
        "stdout": "1 passed", "stderr": "", "elapsed_seconds": 1.25,
        "timeout_seconds": 180, "cpu_limit_seconds": 180,
        "memory_limit_bytes": 4294967296, "parent_hold_mutated": False,
        "patch_authorized": False, "retry_authorized": False,
        "resume_authorized": False, "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    result = persist_repair_child_result(
        store=store, authorization=AUTH, consumption=consumption, execution=execution,
    )
    assert result["status"] == "PERSISTED"
    assert store.revision_writes == 1
    rows = store.state["repair_child_receipts"]
    assert [row["event"] for row in rows] == ["AUTHORIZED", "RESULT"]
    assert rows[-1]["stdout_sha256"] == hashlib.sha256(b"1 passed").hexdigest()
    assert rows[-1]["result_sha256"]


def test_result_receipt_rejects_scope_or_authority_escalation():
    with pytest.raises(RepairChildReceiptError, match="scope_invalid"):
        persist_repair_child_result(
            store=Store({"revision": 1, "repair_child_receipts": []}),
            authorization=AUTH,
            consumption={"status": "CONSUMED", "approval_id": AUTH["approval_id"],
                         "child_task_id": AUTH["child_task_id"], "execution_authorized": True,
                         "patch_authorized": False, "retry_authorized": False,
                         "resume_authorized": False, "hold_clear_authorized": False,
                         "merge_deploy_authorized": False},
            execution={"status": "SUCCEEDED", "child_task_id": AUTH["child_task_id"],
                       "test_path": AUTH["allowed_paths"][0], "patch_sha256": AUTH["repair_patch_sha256"],
                       "changed_paths": ["scripts/unsafe.py"], "returncode": 0,
                       "parent_hold_mutated": False, "patch_authorized": False,
                       "retry_authorized": False, "resume_authorized": False,
                       "hold_clear_authorized": False, "merge_deploy_authorized": False},
        )

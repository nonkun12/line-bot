from datetime import datetime, timezone
import hashlib

import pytest

from scripts.orca_queue_runtime import OrcaQueueRuntime
from scripts.orca_worker_bridge import (
    OrcaWorkerBridge,
    OrcaWorkerBridgeError,
    resolve_claimed_instruction,
)


NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
BASE_SHA = "b" * 40
PRODUCED_SHA = "c" * 40
INSTRUCTION = "tests/test_example.py のみに回帰テストを追加してください。"
DIGEST = hashlib.sha256(INSTRUCTION.encode("utf-8")).hexdigest()


class MemoryStore:
    def __init__(self):
        self.sha = "a" * 40
        self.state = {
            "schema_version": 1,
            "revision": 1,
            "global_hold": False,
            "emergency_stop": False,
            "emergency_stop_event": None,
            "tasks": [],
            "active_lease": None,
            "consumed_approval_ids": [],
        }

    def load(self):
        return self.sha, self.state

    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.sha
        self.state = new_state
        self.sha = chr(ord(self.sha[0]) + 1) * 40
        return self.sha


def valid_receipt(task_id="catalog-task-001"):
    result = {
        "task_id": task_id,
        "status": "PASS",
        "exit_code": 0,
        "base_sha": BASE_SHA,
        "produced_sha": PRODUCED_SHA,
        "run_nonce": "d" * 32,
        "recovery_ai": {"recorded": True},
        "control_tower": {"orchestration": {"allow_continue": True}},
        "rea_artifact": {"status": "PASS"},
    }
    return {
        "task_id": task_id,
        "base_sha": BASE_SHA,
        "instruction_sha256": DIGEST,
        "allowed_paths": ["tests/test_example.py"],
        "result": result,
    }


def setup_bridge(worker):
    store = MemoryStore()
    runtime = OrcaQueueRuntime(store=store, approval_verifier=lambda *_: True)
    paths = ["tests/test_example.py"]
    task = {
        "task_id": "catalog-task-001",
        "base_sha": BASE_SHA,
        "allowed_paths": paths,
        "instruction_sha256": DIGEST,
    }
    approval = {
        "approval_id": "approval-001",
        "task_id": task["task_id"],
        "base_sha": BASE_SHA,
        "allowed_paths": paths,
        "instruction_sha256": DIGEST,
        "expires_at": "2026-12-08T13:00:00Z",
    }
    runtime.admit(task, approval, now=NOW)
    catalog = {
        "version": 1,
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": paths,
        }],
    }
    return store, runtime, OrcaWorkerBridge(runtime=runtime, worker=worker), catalog


def test_resolve_claimed_instruction_binds_exact_catalog_text_and_paths():
    task = {
        "task_id": "catalog-task-001",
        "base_sha": BASE_SHA,
        "allowed_paths": ["tests/test_example.py"],
        "instruction_sha256": DIGEST,
    }
    catalog = {
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": ["tests/test_example.py"],
        }]
    }
    assert resolve_claimed_instruction(
        task, catalog, expected_base_sha=BASE_SHA,
    ) == (INSTRUCTION, ["tests/test_example.py"])


def test_bridge_completes_only_after_identity_bound_rea_receipt(monkeypatch):
    from scripts import rea_control_tower_adapter
    monkeypatch.setattr(rea_control_tower_adapter, "publish_row_has_valid_gates", lambda *_args, **_kwargs: True)
    seen = []
    store, _, bridge, catalog = setup_bridge(
        lambda instruction, paths: seen.append((instruction, paths)) or valid_receipt()
    )
    result = bridge.run_one(
        owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
        catalog=catalog, now=NOW,
    )
    assert result["status"] == "COMPLETED"
    assert result["produced_sha"] == PRODUCED_SHA
    assert seen == [(INSTRUCTION, ["tests/test_example.py"])]
    assert store.state["tasks"][0]["status"] == "done"
    assert store.state["active_lease"] is None


def test_bridge_rejects_boolean_success_without_receipt(monkeypatch):
    store, _, bridge, catalog = setup_bridge(lambda *_: True)
    with pytest.raises(OrcaWorkerBridgeError, match="worker_receipt_invalid"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "failed"
    assert store.state["active_lease"] is None


def test_bridge_rejects_receipt_identity_substitution(monkeypatch):
    from scripts import rea_control_tower_adapter
    monkeypatch.setattr(rea_control_tower_adapter, "publish_row_has_valid_gates", lambda *_args, **_kwargs: True)
    store, _, bridge, catalog = setup_bridge(lambda *_: valid_receipt("other-task"))
    with pytest.raises(OrcaWorkerBridgeError, match="worker_receipt_identity_mismatch"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "failed"
    assert store.state["active_lease"] is None


def test_bridge_rejects_missing_rea_evidence_and_fails_closed(monkeypatch):
    from scripts import rea_control_tower_adapter
    monkeypatch.setattr(rea_control_tower_adapter, "publish_row_has_valid_gates", lambda *_args, **_kwargs: True)
    receipt = valid_receipt()
    receipt["result"]["rea_artifact"] = {"status": "BLOCKED"}
    store, _, bridge, catalog = setup_bridge(lambda *_: receipt)
    with pytest.raises(OrcaWorkerBridgeError, match="worker_rea_evidence_missing"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "failed"
    assert store.state["active_lease"] is None


def test_bridge_rejects_catalog_instruction_substitution_and_fails_task_closed():
    store, _, bridge, catalog = setup_bridge(lambda *_: pytest.fail("worker must not run"))
    catalog["tasks"][0]["instruction"] = "substituted instruction"
    with pytest.raises(OrcaWorkerBridgeError, match="instruction_digest_mismatch"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha=BASE_SHA,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "failed"
    assert store.state["active_lease"] is None


def test_bridge_rejects_wrong_base_sha_before_worker_execution():
    store, _, bridge, catalog = setup_bridge(lambda *_: pytest.fail("worker must not run"))
    with pytest.raises(OrcaWorkerBridgeError, match="task_base_sha_mismatch"):
        bridge.run_one(
            owner="worker-1", run_id="run-1", expected_base_sha="c" * 40,
            catalog=catalog, now=NOW,
        )
    assert store.state["tasks"][0]["status"] == "failed"
    assert store.state["active_lease"] is None


def test_bridge_rejects_catalog_path_scope_expansion():
    task = {
        "task_id": "catalog-task-001",
        "base_sha": BASE_SHA,
        "allowed_paths": ["tests/test_example.py"],
        "instruction_sha256": DIGEST,
    }
    catalog = {
        "tasks": [{
            "id": task["task_id"],
            "instruction": INSTRUCTION,
            "allowed_paths": ["tests/test_example.py", "scripts/unsafe.py"],
        }]
    }
    with pytest.raises(OrcaWorkerBridgeError, match="task_path_scope_mismatch"):
        resolve_claimed_instruction(task, catalog, expected_base_sha=BASE_SHA)

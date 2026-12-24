"""Recovery AI re-admission: history preservation and fail-closed guards."""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import threading
from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import canonical_payload
from scripts.orca_multi_lease_admit import (
    AdmissionError, _validate_three_source_worker_run_ids,
    _verify_canonical_recovery_snapshot, readmit_failed_batch,
)
from scripts.orca_multi_lease_queue import new_state, validate_state
from scripts.orca_worker_bridge import resolve_claimed_instruction
from scripts.recovery_ai import RecoveryStateError, RecoveryStore

BASE = "a" * 40
def _now():
    """Use a fresh clock per test operation; CI suites can run for many minutes."""
    return datetime.now(timezone.utc)
LOGICAL_IDS = ["trial-one", "trial-two", "trial-three"]
INSTRUCTION = "Add one scoped regression test"
ATTEMPT_IDS = [f"{name}.retry-1" for name in LOGICAL_IDS]


class MemoryStore:
    def __init__(self, state):
        self.ref = "1" * 40
        self.state = state
        self.commits = 0
        self.conflict = False

    def load(self):
        return self.ref, copy.deepcopy(self.state)

    def commit(self, *, expected_ref_sha, new_state):
        from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict
        if self.conflict or expected_ref_sha != self.ref:
            raise MultiLeaseStateConflict("multi_lease_ref_changed")
        validate_state(new_state)
        if new_state["revision"] != self.state["revision"] + 1:
            raise AssertionError("revision must advance exactly once")
        self.state = copy.deepcopy(new_state)
        self.ref = format(int(self.ref, 16) + 1, "040x")
        self.commits += 1
        return self.ref


def _failed_task(logical_id, index):
    paths = [f"tests/test_retry_{index}.py"]
    return {
        "task_id": logical_id,
        "attempt_id": logical_id + ".attempt-1",
        "logical_task_id": logical_id,
        "base_sha": BASE,
        "allowed_paths": paths,
        "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
        "status": "failed",
        "attempts": 1,
        "max_attempts": 1,
        "active_lease_id": None,
        "approval": {"approval_id": "old-approval-" + logical_id},
        "rea_evidence": {
            "status": "VERIFIED_PENDING_REVIEW",
            "candidate_sha": "c" * 40,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        },
    }


def _state_with_failed_three():
    state = new_state()
    for index, logical_id in enumerate(LOGICAL_IDS):
        state["tasks"].append(_failed_task(logical_id, index))
        state["results"].append({
            "lease_id": format(index + 1, "064x"),
            "task_id": logical_id,
            "owner": "worker-" + str(index),
            "run_id": "run-" + str(index),
            "base_sha": BASE,
            "status": "failed",
            "evidence_sha256": hashlib.sha256(json.dumps(
                {
                    "task_id": logical_id, "base_sha": BASE,
                    "result": {"status": "FAIL"},
                },
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8")).hexdigest(),
            "recorded_at": _now().isoformat(),
        })
    validate_state(state)
    return state


def _source_evidence(logical_id, record):
    index = LOGICAL_IDS.index(logical_id)
    action = record["last_decision_action"]
    reason = record["last_decision_reason"]
    fingerprint = record["last_fingerprint"]
    failures = record["consecutive_failures"]
    bundle = {
        "task_id": logical_id,
        "base_sha": BASE,
        "run_nonce": "b" * 32,
        "execution_approval": {
            "gate": "PASS", "execution_authorized": True,
            "task_id": logical_id, "base_sha": BASE,
        },
        "rea": {
            "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": BASE,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
        "control_tower": {
            "recorded": True,
            "orchestration": {
                "phase": {
                    "HOLD": "HOLD", "RETRY": "RECOVER",
                    "REPAIR_ONCE": "DIAGNOSE", "STOP_FAIL_CLOSED": "HOLD",
                }[action],
                "next_action": {
                    "HOLD": "HOLD_FOR_REVIEW",
                    "RETRY": "SCHEDULE_BOUNDED_RETRY",
                    "REPAIR_ONCE": "PREPARE_BOUNDED_REPAIR_REVIEW",
                    "STOP_FAIL_CLOSED": "HOLD_FOR_REVIEW",
                }[action],
                "allow_continue": False, "task_id": logical_id,
                "repair_executed": False,
            },
        },
        "recovery_ai": {
            "recorded": True, "status": "FAIL",
            "decision": {
                "action": action, "reason": reason, "task_id": logical_id,
                "fingerprint": fingerprint, "consecutive_failures": failures,
                "requires_human": action == "HOLD",
            },
        },
    }
    digest = hashlib.sha256(json.dumps(
        bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    worker_receipt = {
        "task_id": logical_id, "base_sha": BASE,
        "result": {"status": "FAIL"},
    }
    receipt_digest = hashlib.sha256(json.dumps(
        worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    return {
        "task_id": logical_id,
        "base_sha": BASE,
        "lease_id": format(index + 1, "064x"),
        "run_id": "run-" + str(index),
        "queue_evidence_sha256": receipt_digest,
        "worker_receipt": worker_receipt,
        "worker_receipt_sha256": receipt_digest,
        "evidence_bundle_sha256": digest,
        "evidence_bundle": bundle,
    }


def _source_evidence_digest(logical_id):
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        store = RecoveryStore(Path(directory) / "recovery.json")
        store.record_failure(logical_id, "test_regression", ["tests/test_retry.py::test_x"])
        record = store._read()["tasks"][logical_id]
        return _source_evidence(logical_id, record)["evidence_bundle_sha256"]


def _retry_authorization_id(logical_id):
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        store = RecoveryStore(Path(directory) / "recovery.json")
        store.record_failure(logical_id, "test_regression", ["tests/test_retry.py::test_x"])
        data = store._read()
        data["tasks"][logical_id]["updated_at"] = (_now() - timedelta(seconds=1)).isoformat()
        data["tasks"][logical_id]["source_failure_evidence"] = _source_evidence(logical_id, data["tasks"][logical_id])
        store._write(data)
        return store.issue_retry_authorization(
            logical_id,
            failing_tests=["tests/test_retry.py::test_x"],
            require_source_evidence=True,
        ).authorization_id


def _recovery_store(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    store.ensure_initialized()
    for logical_id in LOGICAL_IDS:
        decision = store.record_failure(logical_id, "test_regression", ["tests/test_retry.py::test_x"])
        assert decision.action == "REPAIR_ONCE"
        data = store._read()
        data["tasks"][logical_id]["updated_at"] = (_now() - timedelta(seconds=1)).isoformat()
        data["tasks"][logical_id]["source_failure_evidence"] = _source_evidence(logical_id, data["tasks"][logical_id])
        store._write(data)
    return store


def _catalog():
    return {"tasks": [
        {
            "id": logical_id,
            "instruction": INSTRUCTION,
            "allowed_paths": [f"tests/test_retry_{index}.py"],
            "execution_approved": True,
        }
        for index, logical_id in enumerate(LOGICAL_IDS)
    ]}


def _signed_approvals(
    attempt_ids, *, now=None, ttl_seconds=600, approval_ids=None,
    base_sha=BASE, retry_authorization_ids=None,
    source_evidence_sha256s=None,
):
    now = now or _now()
    approvals, keys = [], {}
    for index, attempt_id in enumerate(attempt_ids):
        private = Ed25519PrivateKey.generate()
        key_id = "retry-key-" + str(index)
        public = base64.b64encode(private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw,
        )).decode("ascii")
        approval = {
            "schema_version": 1,
            "approval_id": approval_ids[index] if approval_ids else "retry-approval-" + str(index),
            "task_id": attempt_id,
            "logical_task_id": attempt_id.split(".retry-")[0],
            "source_task_id": attempt_id.split(".retry-")[0],
            "retry_authorization_id": (
                retry_authorization_ids[index] if retry_authorization_ids
                else _retry_authorization_id(attempt_id.split(".retry-")[0])
            ),
            "source_evidence_sha256": (
                source_evidence_sha256s[index] if source_evidence_sha256s
                else _source_evidence_digest(attempt_id.split(".retry-")[0])
            ),
            "base_sha": base_sha,
            "allowed_paths": [f"tests/test_retry_{index}.py"],
            "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
            "issued_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": (now + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
            "key_id": key_id,
            "signature": "",
        }
        approval["signature"] = base64.b64encode(
            private.sign(canonical_payload(approval))
        ).decode("ascii")
        approvals.append(approval)
        keys[key_id] = public
    return approvals, keys


def _tasks(base_sha=BASE, retry_authorization_ids=None, failing_tests=None,
           source_evidence_sha256s=None):
    return [
        {"logical_task_id": logical_id, "source_task_id": logical_id, "attempt_id": attempt_id,
         "retry_authorization_id": (
             retry_authorization_ids[index] if retry_authorization_ids
             else _retry_authorization_id(logical_id)
         ),
         "source_evidence_sha256": (
             source_evidence_sha256s[index] if source_evidence_sha256s
             else _source_evidence_digest(logical_id)
         ),
         "base_sha": base_sha,
         "failing_tests": (
             failing_tests if failing_tests is not None
             else ["tests/test_retry.py::test_x"]
         )}
        for index, (logical_id, attempt_id) in enumerate(zip(LOGICAL_IDS, ATTEMPT_IDS))
    ]


def _admit(store, recovery, approvals, keys, *, catalog=None, tasks=None, now=None,
           expected_base_sha=BASE, expected_source_run_ids=None):
    now = now or _now()
    # The canonical Recovery AI ledger is separate from the Orca lease queue.
    store.state.pop("recovery_ai", None)
    return readmit_failed_batch(
        store=store, recovery_store=recovery, tasks=tasks or _tasks(),
        approvals=approvals, catalog=catalog or _catalog(),
        expected_base_sha=expected_base_sha, public_keys=keys, now=now,
        expected_source_run_ids=expected_source_run_ids,
        expected_source_sha=BASE if expected_source_run_ids is not None else None,
    )


@pytest.mark.parametrize("updated_at", [
    "2020-01-01T00:00:00+00:00",
    "2099-01-01T00:00:00+00:00",
])
def test_retry_rejects_stale_or_future_task_record(tmp_path, updated_at):
    recovery = _recovery_store(tmp_path)
    data = recovery._read()
    data["tasks"][LOGICAL_IDS[0]]["updated_at"] = updated_at
    recovery._write(data)
    store = MemoryStore(_state_with_failed_three())
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    with pytest.raises(AdmissionError, match="retry_source_failure_record_stale_or_out_of_order"):
        _admit(store, recovery, approvals, keys)
    assert store.commits == 0


def test_end_to_end_adapter_persistence_and_three_task_readmission(tmp_path):
    from scripts.persist_recovery_failure_hold import persist_failure_hold
    from scripts.recovery_ai_loop_adapter import record_loop_outcome

    local_path = tmp_path / "local-recovery.json"
    durable_path = tmp_path / "durable-state.json"
    durable_path.write_text(json.dumps({
        "version": 1,
        "completed": [],
        "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None},
    }), encoding="utf-8")
    rows = []
    for index, logical_id in enumerate(LOGICAL_IDS):
        outcome = record_loop_outcome(local_path, {
            "task_id": logical_id,
            "status": "FAIL",
            "exit_code": 1,
            "failure_reason": "provider_network_transient",
            "failure_code": "provider_network_transient",
            "base_sha": BASE,
            "produced_sha": BASE,
            "run_nonce": format(index + 1, "032x"),
        })
        assert outcome["decision"]["action"] == "RETRY"
        lease_id = format(index + 1, "064x")
        run_id = "run-" + str(index)
        rows.append({
            "task_id": logical_id,
            "status": "FAIL",
            "exit_code": 1,
            "base_sha": BASE,
            "produced_sha": BASE,
            "run_nonce": format(index + 1, "032x"),
            "failure_reason": "provider_network_transient",
            "failure_code": "provider_network_transient",
            "execution_approval": {
                "gate": "PASS", "execution_authorized": True,
                "task_id": logical_id, "base_sha": BASE,
            },
            "rea": {
                "gate": "PASS", "mode": "OBSERVE_ONLY", "target_sha": BASE,
                "execution_authorized": False, "patch_authorized": False,
                "hold_clear_authorized": False, "merge_deploy_authorized": False,
            },
            "control_tower": {
                "recorded": True,
                "orchestration": {
                    "phase": "RECOVER", "next_action": "SCHEDULE_BOUNDED_RETRY",
                    "allow_continue": False, "task_id": logical_id,
                    "repair_executed": False, "retry_executed": False,
                },
            },
            "recovery_ai": {
                "recorded": True, "status": "FAIL",
                "decision": outcome["decision"],
            },
            "orca_lease": {"lease_id": lease_id, "run_id": run_id},
            "worker_receipt": {
                "task_id": logical_id, "base_sha": BASE,
                "result": {"status": "FAIL", "exit_code": 1},
            },
        })
    results_path = tmp_path / "results.jsonl"
    results_path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8",
    )
    receipt_time = datetime.now(timezone.utc).isoformat()
    queue_state = _state_with_failed_three()
    row_by_id = {row["task_id"]: row for row in rows}
    for receipt in queue_state["results"]:
        receipt["recorded_at"] = receipt_time
        worker_receipt = row_by_id[receipt["task_id"]]["worker_receipt"]
        receipt["evidence_sha256"] = hashlib.sha256(json.dumps(
            worker_receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
    queue_path = tmp_path / "orca-queue.json"
    queue_path.write_text(json.dumps(queue_state), encoding="utf-8")

    persist_failure_hold(
        durable_path, local_path, results_path, orca_queue_path=queue_path,
    )
    durable = json.loads(durable_path.read_text(encoding="utf-8"))
    recovery_path = tmp_path / "durable-recovery.json"
    recovery_path.write_text(json.dumps(durable["recovery_ai"]), encoding="utf-8")
    recovery = RecoveryStore(recovery_path)
    now = datetime.now(timezone.utc)
    authorizations = [
        recovery.issue_retry_authorization(
            logical_id, failing_tests=[], now=now, require_source_evidence=True,
        )
        for logical_id in LOGICAL_IDS
    ]
    assert all(item.authorized is True for item in authorizations)
    authorization_ids = [item.authorization_id for item in authorizations]
    evidence_digests = [
        recovery.task_status(logical_id)["source_failure_evidence"]["evidence_bundle_sha256"]
        for logical_id in LOGICAL_IDS
    ]
    approvals, keys = _signed_approvals(
        ATTEMPT_IDS, now=now, retry_authorization_ids=authorization_ids,
        source_evidence_sha256s=evidence_digests,
    )
    store = MemoryStore(queue_state)
    _admit(
        store, recovery, approvals, keys, now=now,
        tasks=_tasks(
            retry_authorization_ids=authorization_ids, failing_tests=[],
            source_evidence_sha256s=evidence_digests,
        ),
    )
    assert store.commits == 1
    assert len(store.state["tasks"]) == 6
    assert len(store.state["results"]) == 3


def test_retry_preserves_failed_history_and_uses_unique_attempt_identity(tmp_path):
    original = _state_with_failed_three()
    store = MemoryStore(original)
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    commit = _admit(store, _recovery_store(tmp_path), approvals, keys)
    assert commit and store.commits == 1
    updated = store.state
    assert updated["revision"] == 1
    assert len(updated["tasks"]) == 6
    for index, logical_id in enumerate(LOGICAL_IDS):
        failed = next(task for task in updated["tasks"] if task["task_id"] == logical_id)
        assert failed == original["tasks"][index]
        retry = next(task for task in updated["tasks"] if task["task_id"] == ATTEMPT_IDS[index])
        assert retry["attempt_id"] == ATTEMPT_IDS[index]
        assert retry["logical_task_id"] == logical_id
        assert retry["retry_of"] == logical_id
        assert retry["status"] == "queued" and retry["attempts"] == 0
        assert retry["retry_authorization_id"]
        assert retry["prior_evidence_sha256"]
    assert updated["results"] == original["results"]
    assert updated["consumed_approval_ids"] == [a["approval_id"] for a in approvals]
    assert len(updated["consumed_retry_authorizations"]) == 3
    validate_state(updated)


def test_retry_task_stays_catalog_bound_for_worker_validation(tmp_path):
    store = MemoryStore(_state_with_failed_three())
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    _admit(store, _recovery_store(tmp_path), approvals, keys)
    retry = next(task for task in store.state["tasks"] if task["task_id"] == ATTEMPT_IDS[0])
    instruction, paths = resolve_claimed_instruction(
        retry, _catalog(), expected_base_sha=BASE,
    )
    assert instruction == INSTRUCTION
    assert paths == ["tests/test_retry_0.py"]


def test_expired_approval_rejects_entire_batch(tmp_path):
    store = MemoryStore(_state_with_failed_three())
    approvals, keys = _signed_approvals(ATTEMPT_IDS, now=_now() - timedelta(hours=2), ttl_seconds=60)
    with pytest.raises(AdmissionError, match="retry_approval_rejected"):
        _admit(store, _recovery_store(tmp_path), approvals, keys)
    assert store.commits == 0
    assert len(store.state["tasks"]) == 3


def test_replayed_approval_rejects_batch(tmp_path):
    recovery = _recovery_store(tmp_path)
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    store = MemoryStore(_state_with_failed_three())
    _admit(store, recovery, approvals, keys)
    second = MemoryStore(store.state)
    replay_ids = [attempt + ".replay" for attempt in ATTEMPT_IDS]
    original_ids = [approval["approval_id"] for approval in approvals]
    replay_approvals, replay_keys = _signed_approvals(replay_ids, approval_ids=original_ids)
    replay_tasks = [
        {"logical_task_id": logical_id, "source_task_id": logical_id, "attempt_id": attempt,
         "retry_authorization_id": _retry_authorization_id(logical_id),
         "source_evidence_sha256": _source_evidence_digest(logical_id),
         "base_sha": BASE, "failing_tests": ["tests/test_retry.py::test_x"]}
        for logical_id, attempt in zip(LOGICAL_IDS, replay_ids)
    ]
    with pytest.raises(AdmissionError, match="approval_reused"):
        _admit(second, recovery, replay_approvals, replay_keys, tasks=replay_tasks)
    assert second.commits == 0


def test_retry_limit_blocks_second_re_admission_of_same_failure(tmp_path):
    recovery = _recovery_store(tmp_path)
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    store = MemoryStore(_state_with_failed_three())
    _admit(store, recovery, approvals, keys)
    assert recovery.issue_retry_authorization(LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"], require_source_evidence=True).authorized is True
    # A new failure for the same fingerprint exhausts the one-repair budget.
    recovery.record_failure(LOGICAL_IDS[0], "test_regression", ["tests/test_retry.py::test_x"])
    with pytest.raises(RecoveryStateError, match="recovery_ai_global_or_task_hold_active"):
        recovery.issue_retry_authorization(
            LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"],
            require_source_evidence=True,
        )
    new_ids = [attempt + ".again" for attempt in ATTEMPT_IDS]
    new_approvals, new_keys = _signed_approvals(new_ids)
    tasks = [
        {"logical_task_id": logical_id, "source_task_id": logical_id, "attempt_id": attempt,
         "retry_authorization_id": _retry_authorization_id(logical_id),
         "base_sha": BASE, "failing_tests": ["tests/test_retry.py::test_x"]}
        for logical_id, attempt in zip(LOGICAL_IDS, new_ids)
    ]
    with pytest.raises(AdmissionError, match="retry_source_rea_control_evidence_mismatch"):
        _admit(store, recovery, new_approvals, new_keys, tasks=tasks)
    assert store.commits == 1


def test_unknown_failure_is_not_authorized(tmp_path):
    recovery = RecoveryStore(tmp_path / "unknown.json")
    recovery.ensure_initialized()
    assert recovery.record_failure(LOGICAL_IDS[0], "unknown").action == "HOLD"
    with pytest.raises(RecoveryStateError, match="recovery_ai_global_or_task_hold_active"):
        recovery.issue_retry_authorization(LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"])


def test_cas_conflict_fails_closed_without_retry(tmp_path):
    store = MemoryStore(_state_with_failed_three())
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    store.conflict = True
    with pytest.raises(AdmissionError, match="retry_cas_conflict"):
        _admit(store, _recovery_store(tmp_path), approvals, keys)
    assert store.commits == 0


def test_concurrent_re_admission_commits_once(tmp_path):
    from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict

    class LockedStore(MemoryStore):
        def __init__(self, state):
            super().__init__(state)
            self.lock = threading.Lock()

        def commit(self, *, expected_ref_sha, new_state):
            with self.lock:
                if expected_ref_sha != self.ref:
                    raise MultiLeaseStateConflict("multi_lease_ref_changed")
                validate_state(new_state)
                self.state = copy.deepcopy(new_state)
                self.ref = format(int(self.ref, 16) + 1, "040x")
                self.commits += 1
                return self.ref

    recovery = _recovery_store(tmp_path)
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    store = LockedStore(_state_with_failed_three())
    barrier = threading.Barrier(2)
    outcomes = []

    def writer():
        barrier.wait(timeout=5)
        try:
            _admit(store, recovery, approvals, keys)
            outcomes.append("committed")
        except AdmissionError as exc:
            outcomes.append(str(exc))

    threads = [threading.Thread(target=writer) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)
    assert outcomes.count("committed") == 1
    # The second writer may observe the committed attempt during validation,
    # or race at the CAS boundary; both outcomes fail closed without a second commit.
    assert sum(outcome in {"retry_cas_conflict", "retry_attempt_id_collision"} for outcome in outcomes) == 1
    assert store.commits == 1
    assert len(store.state["tasks"]) == 6


def test_one_invalid_member_prevents_partial_three_task_registration(tmp_path):
    store = MemoryStore(_state_with_failed_three())
    original_results = copy.deepcopy(store.state["results"])
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    approvals[1]["signature"] = base64.b64encode(b"x" * 64).decode("ascii")
    with pytest.raises(AdmissionError, match="retry_approval_rejected"):
        _admit(store, _recovery_store(tmp_path), approvals, keys)
    assert store.commits == 0
    assert len(store.state["tasks"]) == 3
    assert store.state["results"] == original_results


def test_retry_rebases_to_fixed_main_sha_without_mutating_failed_source(tmp_path):
    fixed_sha = "b" * 40
    original = _state_with_failed_three()
    store = MemoryStore(original)
    approvals, keys = _signed_approvals(ATTEMPT_IDS, base_sha=fixed_sha)
    _admit(
        store, _recovery_store(tmp_path), approvals, keys,
        tasks=_tasks(base_sha=fixed_sha), expected_base_sha=fixed_sha,
    )
    assert store.state["tasks"][:3] == original["tasks"]
    for attempt_id in ATTEMPT_IDS:
        retry = next(row for row in store.state["tasks"] if row["task_id"] == attempt_id)
        assert retry["base_sha"] == fixed_sha
        assert retry["approval"]["base_sha"] == fixed_sha
        assert retry["retry_of"] in LOGICAL_IDS


def test_retry_rejects_tampered_persisted_evidence_bundle(tmp_path):
    recovery = _recovery_store(tmp_path)
    data = recovery._read()
    binding = data["tasks"][LOGICAL_IDS[0]]["source_failure_evidence"]
    binding["evidence_bundle"]["rea"]["gate"] = "BLOCKED"
    recovery._write(data)
    with pytest.raises(RecoveryStateError, match="evidence digest mismatch"):
        recovery.issue_retry_authorization(
            LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"],
            require_source_evidence=True,
        )


def test_retry_rejects_self_consistent_bundle_with_wrong_recovery_fingerprint(tmp_path):
    recovery = _recovery_store(tmp_path)
    data = recovery._read()
    binding = data["tasks"][LOGICAL_IDS[0]]["source_failure_evidence"]
    binding["evidence_bundle"]["recovery_ai"]["decision"]["fingerprint"] = "f" * 64
    binding["evidence_bundle_sha256"] = hashlib.sha256(json.dumps(
        binding["evidence_bundle"], ensure_ascii=False, sort_keys=True,
        separators=(",", ":"),
    ).encode()).hexdigest()
    recovery._write(data)
    with pytest.raises(RecoveryStateError, match="does not match persisted Recovery AI record"):
        recovery.issue_retry_authorization(
            LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"],
            require_source_evidence=True,
        )


def test_retry_rejects_source_receipt_evidence_digest_mismatch(tmp_path):
    state = _state_with_failed_three()
    store = MemoryStore(state)
    recovery = _recovery_store(tmp_path)
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    tasks = _tasks()
    tasks[0]["failing_tests"] = ["tests/test_retry.py::test_x"]
    store.state["results"][0]["evidence_sha256"] = "f" * 64
    with pytest.raises(AdmissionError, match="retry_source_rea_control_evidence_mismatch"):
        _admit(store, recovery, approvals, keys, tasks=tasks)
    assert store.commits == 0
    assert len(store.state["tasks"]) == 3


def test_remote_recovery_snapshot_must_match_before_queue_commit(monkeypatch):
    expected = {"schema_version": 1, "tasks": {}, "checkpoint": None}
    remote_document = {"recovery_ai": expected}
    encoded = base64.b64encode(json.dumps(remote_document).encode()).decode()
    payload = json.dumps({"encoding": "base64", "content": encoded}).encode()

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self, size):
            return payload

    monkeypatch.setattr(
        "scripts.orca_multi_lease_admit.urllib.request.urlopen",
        lambda request, timeout: Response(),
    )

    class Store:
        token = "test-token"
        repository = "owner/repo"

    _verify_canonical_recovery_snapshot(Store(), expected)
    with pytest.raises(AdmissionError, match="recovery_ai_snapshot_changed"):
        _verify_canonical_recovery_snapshot(
            Store(), {"schema_version": 1, "tasks": {"new": {}}, "checkpoint": None},
        )


def test_retry_workflow_is_explicitly_gated_and_serialized_with_ledger_writer():
    admission = Path(".github/workflows/orca-multi-lease-signed-admission.yml").read_text()
    loop = Path(".github/workflows/distributed-autonomous-loop.yml").read_text()
    assert "ORCA_MULTI_LEASE_ADMISSION_MODE: ${{ inputs.mode }}" in admission
    assert 'if os.environ["ORCA_MULTI_LEASE_ADMISSION_MODE"] == "retry":' in admission
    assert "readmit_failed_batch(" in Path("scripts/orca_multi_lease_admit.py").read_text()
    shared_group = "group: recovery-ai-ledger-and-orca-admission"
    assert shared_group in admission
    assert shared_group in loop
    for writer in (
        ".github/workflows/recovery-ai-resume-review.yml",
        ".github/workflows/register-resume-review.yml",
        ".github/workflows/distributed-loop-auto-recovery.yml",
    ):
        assert shared_group in Path(writer).read_text()



def test_retry_rejects_tampered_source_failure_evidence_bundle(tmp_path):
    recovery = _recovery_store(tmp_path)
    data = recovery._read()
    binding = data["tasks"][LOGICAL_IDS[0]]["source_failure_evidence"]
    binding["evidence_bundle"]["control_tower"]["orchestration"]["phase"] = "HOLD"
    recovery._write(data)
    store = MemoryStore(_state_with_failed_three())
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    with pytest.raises(AdmissionError, match="retry_source_evidence_digest_mismatch"):
        _admit(store, recovery, approvals, keys)
    assert store.commits == 0
    assert len(store.state["tasks"]) == 3



def test_retry_source_run_binding_rejects_receipt_from_another_run():
    from scripts.orca_multi_lease_admit import _validate_retry_source_run_binding

    source = {"base_sha": BASE}
    receipt = {"base_sha": BASE, "run_id": "90000000002"}
    _validate_retry_source_run_binding(
        source, receipt, expected_source_run_id="90000000002", expected_source_sha=BASE,
    )
    with pytest.raises(AdmissionError, match="retry_source_run_identity_mismatch"):
        _validate_retry_source_run_binding(
            source, receipt, expected_source_run_id="90000000003", expected_source_sha=BASE,
        )
    with pytest.raises(AdmissionError, match="retry_source_run_identity_mismatch"):
        _validate_retry_source_run_binding(
            source, receipt, expected_source_run_id="90000000002", expected_source_sha="b" * 40,
        )



def test_signed_retry_admission_does_not_authorize_repair_or_worker_execution():
    from pathlib import Path

    admission = Path("scripts/orca_multi_lease_admit.py").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/distributed-loop-auto-recovery.yml").read_text(encoding="utf-8")
    assert 'output.write("retry_admitted=true" + chr(10))' in admission
    assert 'output.write("repair_authorized=false" + chr(10))' in admission
    assert 'output.write("execution_authorized=false" + chr(10))' in admission
    assert "steps.retry_admission.outputs.repair_authorized == 'true'" in workflow
    assert "steps.retry_admission.outputs.authorized == 'true'" not in workflow



def test_recovery_workflow_has_read_permission_for_sigstore_attestation_verification():
    from pathlib import Path

    workflow = Path(".github/workflows/distributed-loop-auto-recovery.yml").read_text(encoding="utf-8")
    permissions = workflow.split("permissions:", 1)[1].split("\njobs:", 1)[0]
    assert "attestations: read" in permissions


def test_worker_run_identity_is_cryptographically_bound_to_retry_approval():
    from scripts.orca_approval_verifier import ApprovalVerificationError, verify_ed25519_approval
    from scripts.orca_task_approval_signer import build_signed_task_approval

    private = Ed25519PrivateKey.generate()
    public = base64.b64encode(private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw,
    )).decode("ascii")
    task = {
        "task_id": "trial-one.retry-worker-bound",
        "logical_task_id": "trial-one",
        "source_task_id": "trial-one",
        "retry_authorization_id": "retry-auth-1",
        "source_evidence_sha256": "d" * 64,
        "source_worker_run_id": "90000000001",
        "base_sha": BASE,
        "allowed_paths": ["tests/test_retry_0.py"],
        "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
    }
    approval = build_signed_task_approval(
        task, private, key_id="worker-bound-key", now=None,
    )
    assert approval["source_worker_run_id"] == "90000000001"
    assert verify_ed25519_approval(
        approval, task, {"worker-bound-key": public}, now=None,
    ) is True

    substituted = {**task, "source_worker_run_id": "90000000002"}
    with pytest.raises(ApprovalVerificationError, match="approval_scope_mismatch"):
        verify_ed25519_approval(
            approval, substituted, {"worker-bound-key": public}, now=None,
        )


def test_three_worker_source_run_ids_are_distinct_and_exact():
    from scripts.orca_multi_lease_admit import _validate_retry_source_run_binding

    source = {"base_sha": BASE}
    for worker_index in (1, 2, 3):
        run_id = str(90000000000 + worker_index)
        receipt = {"base_sha": BASE, "run_id": run_id}
        _validate_retry_source_run_binding(
            source, receipt, expected_source_run_id=run_id,
            expected_source_sha=BASE,
        )
        wrong = str(90000000000 + ((worker_index % 3) + 1))
        with pytest.raises(AdmissionError, match="retry_source_run_identity_mismatch"):
            _validate_retry_source_run_binding(
                source, receipt, expected_source_run_id=wrong,
                expected_source_sha=BASE,
            )
    for invalid in ("123456789:1", "0", "123456789:2:1", "run-1"):
        with pytest.raises(AdmissionError, match="retry_source_run_identity_mismatch"):
            _validate_retry_source_run_binding(
                source, {"base_sha": BASE, "run_id": invalid},
                expected_source_run_id=invalid, expected_source_sha=BASE,
            )


def test_retry_source_run_batch_requires_three_distinct_numeric_actions_run_ids():
    _validate_three_source_worker_run_ids({
        LOGICAL_IDS[0]: "90000000001",
        LOGICAL_IDS[1]: "90000000002",
        LOGICAL_IDS[2]: "90000000003",
    }, LOGICAL_IDS)


@pytest.mark.parametrize("values", [
    ["90000000001", "90000000001", "90000000003"],
    ["90000000001:1", "90000000002:2", "90000000003:3"],
    ["run-one", "90000000002", "90000000003"],
])
def test_retry_source_run_batch_rejects_non_distinct_or_non_numeric_ids(values):
    with pytest.raises(AdmissionError, match="retry_source_worker_run_batch_mismatch"):
        _validate_three_source_worker_run_ids(dict(zip(LOGICAL_IDS, values)), LOGICAL_IDS)


def test_retry_batch_rejects_reused_worker_run_identity_before_mutation(tmp_path):
    store = MemoryStore(_state_with_failed_three())
    recovery = _recovery_store(tmp_path)
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    tasks = _tasks()
    reused = {
        LOGICAL_IDS[0]: "90000000001",
        LOGICAL_IDS[1]: "90000000001",
        LOGICAL_IDS[2]: "90000000003",
    }
    with pytest.raises(AdmissionError, match="retry_source_worker_run_batch_mismatch"):
        _admit(
            store, recovery, approvals, keys, tasks=tasks,
            expected_source_run_ids=reused,
        )
    assert store.commits == 0
    assert len(store.state["tasks"]) == 3


def test_admission_workflow_uses_canonical_approval_ttl():
    workflow = Path(".github/workflows/orca-multi-lease-signed-admission.yml").read_text(encoding="utf-8")
    retry_builder = Path("scripts/orca_multi_lease_retry_builder.py").read_text(encoding="utf-8")
    assert workflow.count("ttl_seconds=1800") == 2
    assert "ttl_seconds=900" not in workflow
    assert "ttl_seconds=1800" in retry_builder
    assert "ttl_seconds=900" not in retry_builder


def test_retry_source_selection_uses_explicit_failed_attempt_when_history_has_multiple_failures(tmp_path):
    state = _state_with_failed_three()
    # Preserve an earlier failed retry attempt for the same logical task.
    prior = copy.deepcopy(state["tasks"][0])
    prior["task_id"] = LOGICAL_IDS[0] + ".retry-0"
    prior["attempt_id"] = prior["task_id"]
    prior["source_task_id"] = LOGICAL_IDS[0]
    state["tasks"].append(prior)
    state["results"].append({
        "lease_id": format(101, "064x"),
        "task_id": prior["task_id"],
        "owner": "worker-prior",
        "run_id": "prior-run",
        "base_sha": BASE,
        "status": "failed",
        "evidence_sha256": hashlib.sha256(b"prior-retry-failure").hexdigest(),
        "recorded_at": _now().isoformat(),
    })
    validate_state(state)

    recovery = _recovery_store(tmp_path)
    store = MemoryStore(state)
    approvals, keys = _signed_approvals(ATTEMPT_IDS)

    # The requested retry explicitly names the original immutable failure.
    committed_ref = _admit(store, recovery, approvals, keys)
    assert committed_ref == store.ref
    assert store.commits == 1
    assert any(row["task_id"] == ATTEMPT_IDS[0] for row in store.state["tasks"])


def test_retry_builder_requires_exact_canonical_parent_run_attempt():
    from scripts.orca_multi_lease_retry_builder import (
        RetryBuilderError, _validate_source_parent_run,
    )

    recovery = {
        "last_source_run": {
            "run_id": "51300000000", "run_attempt": 2, "head_sha": BASE,
        },
    }
    _validate_source_parent_run(
        recovery, source_run_id="51300000000", source_attempt="2", source_sha=BASE,
    )
    for source_id, attempt, sha in (
        ("51300000001", "2", BASE),
        ("51300000000", "1", BASE),
        ("51300000000", "2", "b" * 40),
    ):
        with pytest.raises(RetryBuilderError, match="parent_run_not_canonical"):
            _validate_source_parent_run(
                recovery, source_run_id=source_id, source_attempt=attempt, source_sha=sha,
            )

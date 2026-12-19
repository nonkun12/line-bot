"""Recovery AI re-admission: history preservation and fail-closed guards."""
from __future__ import annotations

import base64
import copy
import hashlib
import threading
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_approval_verifier import canonical_payload
from scripts.orca_multi_lease_admit import AdmissionError, readmit_failed_batch
from scripts.orca_multi_lease_queue import new_state, validate_state
from scripts.orca_worker_bridge import resolve_claimed_instruction
from scripts.recovery_ai import RecoveryStore

BASE = "a" * 40
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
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
            "evidence_sha256": format(index + 0x100, "064x"),
            "recorded_at": NOW.isoformat(),
        })
    validate_state(state)
    return state


def _recovery_store(tmp_path):
    store = RecoveryStore(tmp_path / "recovery.json")
    store.ensure_initialized()
    for logical_id in LOGICAL_IDS:
        decision = store.record_failure(logical_id, "test_regression", ["tests/test_retry.py::test_x"])
        assert decision.action == "REPAIR_ONCE"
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


def _signed_approvals(attempt_ids, *, now=NOW, ttl_seconds=600, approval_ids=None, base_sha=BASE):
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


def _tasks(base_sha=BASE):
    return [
        {"logical_task_id": logical_id, "source_task_id": logical_id, "attempt_id": attempt_id,
         "base_sha": base_sha, "failing_tests": ["tests/test_retry.py::test_x"]}
        for logical_id, attempt_id in zip(LOGICAL_IDS, ATTEMPT_IDS)
    ]


def _admit(store, recovery, approvals, keys, *, catalog=None, tasks=None, now=NOW, expected_base_sha=BASE):
    # The canonical Recovery AI ledger is separate from the Orca lease queue.
    store.state.pop("recovery_ai", None)
    return readmit_failed_batch(
        store=store, recovery_store=recovery, tasks=tasks or _tasks(),
        approvals=approvals, catalog=catalog or _catalog(),
        expected_base_sha=expected_base_sha, public_keys=keys, now=now,
    )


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
    approvals, keys = _signed_approvals(ATTEMPT_IDS, now=NOW - timedelta(hours=2), ttl_seconds=60)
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
         "base_sha": BASE}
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
    assert recovery.issue_retry_authorization(LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"]).authorized is True
    # A new failure for the same fingerprint exhausts the one-repair budget.
    recovery.record_failure(LOGICAL_IDS[0], "test_regression", ["tests/test_retry.py::test_x"])
    assert recovery.issue_retry_authorization(LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"]).authorized is False
    new_ids = [attempt + ".again" for attempt in ATTEMPT_IDS]
    new_approvals, new_keys = _signed_approvals(new_ids)
    tasks = [
        {"logical_task_id": logical_id, "source_task_id": logical_id, "attempt_id": attempt,
         "base_sha": BASE, "failing_tests": ["tests/test_retry.py::test_x"]}
        for logical_id, attempt in zip(LOGICAL_IDS, new_ids)
    ]
    with pytest.raises(AdmissionError, match="retry_not_authorized"):
        _admit(store, recovery, new_approvals, new_keys, tasks=tasks)
    assert store.commits == 1


def test_unknown_failure_is_not_authorized(tmp_path):
    recovery = RecoveryStore(tmp_path / "unknown.json")
    recovery.ensure_initialized()
    assert recovery.record_failure(LOGICAL_IDS[0], "unknown").action == "HOLD"
    assert recovery.issue_retry_authorization(LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"]).authorized is False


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
    assert outcomes.count("retry_cas_conflict") == 1
    assert store.commits == 1
    assert len(store.state["tasks"]) == 6


def test_one_invalid_member_prevents_partial_three_task_registration(tmp_path):
    store = MemoryStore(_state_with_failed_three())
    approvals, keys = _signed_approvals(ATTEMPT_IDS)
    approvals[1]["signature"] = base64.b64encode(b"x" * 64).decode("ascii")
    with pytest.raises(AdmissionError, match="retry_approval_rejected"):
        _admit(store, _recovery_store(tmp_path), approvals, keys)
    assert store.commits == 0
    assert len(store.state["tasks"]) == 3
    assert store.state["results"] == _state_with_failed_three()["results"]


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



def test_retry_authorization_rejects_empty_failure_tests(tmp_path):
    recovery = _recovery_store(tmp_path)
    with pytest.raises(Exception, match="retry failing test evidence missing"):
        recovery.issue_retry_authorization(LOGICAL_IDS[0])


def test_retry_authorization_obeys_global_security_hold(tmp_path):
    recovery = _recovery_store(tmp_path)
    recovery.record_failure("unrelated-security-task", "security_violation", ["tests/security.py::test_guard"])
    with pytest.raises(Exception, match="global or task HOLD"):
        recovery.issue_retry_authorization(
            LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"]
        )


@pytest.mark.parametrize("timestamp,error", [
    ("2020-01-01T00:00:00+00:00", "stale"),
    ("2035-01-01T00:00:00+00:00", "future"),
])
def test_retry_authorization_rejects_stale_or_future_recovery_state(tmp_path, timestamp, error):
    recovery = _recovery_store(tmp_path)
    data = json.loads(recovery.path.read_text(encoding="utf-8"))
    data["state_updated_at"] = timestamp
    recovery.path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(Exception, match=error):
        recovery.issue_retry_authorization(
            LOGICAL_IDS[0], failing_tests=["tests/test_retry.py::test_x"]
        )

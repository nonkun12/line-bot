from datetime import datetime, timedelta, timezone
import base64
import copy
import hashlib
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from scripts.orca_approval_verifier import canonical_payload
from scripts.orca_multi_lease_admit import AdmissionError, admit_batch
from scripts.orca_multi_lease_queue import new_state, validate_state

BASE = "a" * 40
TASK_IDS = [
    "task-refill-read-json-test-20261102",
    "proposal-generator-unknown-goal-status-exclusion-regression-20261125",
    "queue-progress-rejects-whitespace-only-task-id-20261204",
]
INSTRUCTION = "Add one scoped regression test"

SIGNED_TRIAL_IDS = [
    "agent-event-id-length-boundary-20261231",
    "agent-parent-task-id-length-boundary-20261231",
    "agent-role-length-boundary-20261231",
]

def make_batch(task_ids=TASK_IDS):
    tasks, approvals, keys, catalog_tasks = [], [], {}, []
    now = datetime.now(timezone.utc)
    for index, task_id in enumerate(task_ids):
        paths = [f"tests/test_trial_{index}.py"]
        task = {"task_id": task_id, "base_sha": BASE, "allowed_paths": paths,
                "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest()}
        private = Ed25519PrivateKey.generate()
        public = base64.b64encode(private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw)).decode("ascii")
        approval = {"schema_version": 1, "approval_id": "approval-" + task_id,
            "task_id": task_id, "base_sha": BASE, "allowed_paths": paths,
            "instruction_sha256": task["instruction_sha256"],
            "issued_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
            "key_id": "key-" + str(index), "signature": ""}
        approval["signature"] = base64.b64encode(
            private.sign(canonical_payload(approval))).decode("ascii")
        tasks.append(task)
        approvals.append(approval)
        keys[approval["key_id"]] = public
        catalog_tasks.append({"id": task_id, "instruction": INSTRUCTION,
            "allowed_paths": paths, "execution_approved": True})
    return tasks, approvals, keys, {"tasks": catalog_tasks}

class MemoryStore:
    def __init__(self):
        self.ref = "1" * 40
        self.state = new_state()
        self.commits = 0
    def load(self):
        return self.ref, copy.deepcopy(self.state)
    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.ref
        validate_state(new_state)
        assert new_state["revision"] == self.state["revision"] + 1
        self.state = copy.deepcopy(new_state)
        self.ref = format(int(self.ref, 16) + 1, "040x")
        self.commits += 1
        return self.ref

def admit(store, tasks, approvals, keys, catalog, base=BASE):
    return admit_batch(tasks=tasks, approvals=approvals, catalog=catalog,
        expected_base_sha=base, public_keys=keys, store=store)

def test_three_signed_tasks_are_admitted_with_exactly_one_atomic_commit():
    tasks, approvals, keys, catalog = make_batch()
    store = MemoryStore()
    commit = admit(store, tasks, approvals, keys, catalog)
    assert commit and store.commits == 1
    assert store.state["revision"] == 1
    assert {row["task_id"] for row in store.state["tasks"]} == set(TASK_IDS)
    assert all(row["status"] == "queued" and row["attempts"] == 0
               and row["max_attempts"] == 1 for row in store.state["tasks"])
    assert store.state["leases"] == {} and store.state["results"] == []

def test_invalid_signature_in_any_member_rejects_entire_batch_without_write():
    tasks, approvals, keys, catalog = make_batch()
    approvals[1]["signature"] = base64.b64encode(b"x" * 64).decode("ascii")
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="approval_rejected"):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0 and store.state["revision"] == 0
    assert store.state["tasks"] == []

@pytest.mark.parametrize("flag,reason", [
    ("global_hold", "global_hold"),
    ("emergency_stop", "emergency_stop"),
])
def test_safety_holds_block_entire_batch(flag, reason):
    tasks, approvals, keys, catalog = make_batch()
    store = MemoryStore()
    store.state[flag] = True
    with pytest.raises(AdmissionError, match=reason):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0

def test_batch_must_contain_exactly_the_three_allowlisted_task_ids():
    tasks, approvals, keys, catalog = make_batch()
    tasks[0]["task_id"] = "unapproved-task"
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="task_set_mismatch"):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0

def test_duplicate_approval_ids_reject_batch_before_write():
    tasks, approvals, keys, catalog = make_batch()
    approvals[1]["approval_id"] = approvals[0]["approval_id"]
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="duplicate_approval_id"):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0

def test_base_sha_mismatch_in_one_task_rejects_entire_batch():
    tasks, approvals, keys, catalog = make_batch()
    tasks[2]["base_sha"] = "b" * 40
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="base_sha_mismatch"):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0

def test_catalog_must_approve_every_task():
    tasks, approvals, keys, catalog = make_batch()
    catalog["tasks"][2]["execution_approved"] = False
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="not_approved"):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0

def test_replay_of_existing_approval_blocks_entire_batch():
    tasks, approvals, keys, catalog = make_batch()
    store = MemoryStore()
    store.state["tasks"].append({"task_id": "old-task", "base_sha": BASE,
        "allowed_paths": ["tests/old.py"], "status": "failed",
        "attempts": 1, "max_attempts": 1, "active_lease_id": None,
        "approval": approvals[0]})
    with pytest.raises(AdmissionError, match="replay_detected"):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0


def test_replaces_only_stale_unattempted_queued_trial_tasks_atomically():
    tasks, approvals, keys, catalog = make_batch()
    store = MemoryStore()
    old_tasks = []
    for index, task_id in enumerate(TASK_IDS):
        old_tasks.append({
            "task_id": task_id,
            "base_sha": "f" * 40,
            "allowed_paths": [f"tests/old_{index}.py"],
            "instruction_sha256": "0" * 64,
            "status": "queued",
            "attempts": 0,
            "max_attempts": 1,
            "active_lease_id": None,
            "approval": {"approval_id": "old-approval-" + task_id},
        })
    store.state["tasks"] = old_tasks
    admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 1
    assert store.state["revision"] == 1
    assert len(store.state["tasks"]) == 3
    assert {row["base_sha"] for row in store.state["tasks"]} == {BASE}
    assert {row["task_id"] for row in store.state["tasks"]} == set(TASK_IDS)
    assert all(row["approval"]["approval_id"].startswith("approval-")
               for row in store.state["tasks"])


@pytest.mark.parametrize("changes", [
    {"attempts": 1},
    {"base_sha": BASE},
])
def test_does_not_replace_active_attempted_or_current_base_trial_task(changes):
    tasks, approvals, keys, catalog = make_batch()
    store = MemoryStore()
    row = {
        "task_id": TASK_IDS[0], "base_sha": "f" * 40,
        "allowed_paths": ["tests/old.py"], "instruction_sha256": "0" * 64,
        "status": "queued", "attempts": 0, "max_attempts": 1,
        "active_lease_id": None, "approval": {"approval_id": "old-approval"},
    }
    row.update(changes)
    store.state["tasks"] = [row]
    with pytest.raises(AdmissionError, match="not_replaceable|already_exists"):
        admit(store, tasks, approvals, keys, catalog)
    assert store.commits == 0
    assert store.state["tasks"] == [row]


def test_signed_trial_batch_admits_fresh_catalog_tasks_without_reusing_failed_ids():
    tasks, approvals, keys, catalog = make_batch(SIGNED_TRIAL_IDS)
    store = MemoryStore()
    legacy_ids = [
        "task-refill-cli-test-20261225",
        "catalog-exhaustion-analyzer-main-fail-closed-20261225",
        "chain-job-ai-rejects-more-than-max-results-20261225",
    ]
    store.state["tasks"] = [{
        "task_id": task_id,
        "base_sha": "8" * 40,
        "allowed_paths": ["tests/legacy.py"],
        "instruction_sha256": "0" * 64,
        "status": "failed",
        "attempts": 1,
        "max_attempts": 1,
        "active_lease_id": None,
        "approval": {"approval_id": "legacy-" + task_id},
    } for task_id in legacy_ids]

    admit(store, tasks, approvals, keys, catalog)

    assert store.commits == 1
    assert {row["task_id"] for row in store.state["tasks"] if row["status"] == "queued"} == set(SIGNED_TRIAL_IDS)
    assert {row["task_id"] for row in store.state["tasks"] if row["status"] == "failed"} == set(legacy_ids)

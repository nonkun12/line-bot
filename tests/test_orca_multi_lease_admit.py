from datetime import datetime, timedelta, timezone
import base64
import copy
import hashlib
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from scripts.orca_approval_verifier import canonical_payload
from scripts.orca_multi_lease_admit import AdmissionError, admit_one
from scripts.orca_multi_lease_queue import new_state, validate_state

BASE = "a" * 40
TASK_ID = "ai-speaker-empty-transcript-no-brain-call"
INSTRUCTION = "Add one scoped regression test"
PATHS = ["tests/test_example.py"]

def make_catalog(approved=True):
    return {"tasks": [{"id": TASK_ID, "instruction": INSTRUCTION,
        "allowed_paths": PATHS, "execution_approved": approved}]}

def make_task(task_id=TASK_ID):
    return {"task_id": task_id, "base_sha": BASE, "allowed_paths": PATHS,
        "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest()}

def make_signature(task_id=TASK_ID):
    now = datetime.now(timezone.utc)
    private = Ed25519PrivateKey.generate()
    public = base64.b64encode(private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw)).decode("ascii")
    task = make_task(task_id)
    approval = {"schema_version": 1, "approval_id": "approval-" + task_id,
        "task_id": task_id, "base_sha": BASE, "allowed_paths": PATHS,
        "instruction_sha256": task["instruction_sha256"],
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
        "key_id": "test-key", "signature": ""}
    approval["signature"] = base64.b64encode(
        private.sign(canonical_payload(approval))).decode("ascii")
    return task, approval, {"test-key": public}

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

def admit(store, task, approval, keys, catalog=None, base=BASE):
    return admit_one(task=task, approval=approval,
        catalog=catalog or make_catalog(), expected_base_sha=base,
        public_keys=keys, store=store)

def test_admission_appends_one_verified_task_without_claiming_it():
    task, approval, keys = make_signature()
    store = MemoryStore()
    commit = admit(store, task, approval, keys)
    row = store.state["tasks"][0]
    assert commit and store.commits == 1
    assert row["task_id"] == TASK_ID and row["status"] == "queued"
    assert row["attempts"] == 0 and row["max_attempts"] == 1
    assert row["approval"] == approval
    assert store.state["revision"] == 1
    assert store.state["leases"] == {} and store.state["results"] == []

def test_invalid_signature_is_rejected_without_queue_write():
    task, approval, keys = make_signature()
    approval["signature"] = base64.b64encode(b"x" * 64).decode("ascii")
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="approval_rejected"):
        admit(store, task, approval, keys)
    assert store.commits == 0 and store.state["revision"] == 0

@pytest.mark.parametrize("flag,reason", [
    ("global_hold", "global_hold"),
    ("emergency_stop", "emergency_stop"),
])
def test_safety_holds_block_admission(flag, reason):
    task, approval, keys = make_signature()
    store = MemoryStore()
    store.state[flag] = True
    with pytest.raises(AdmissionError, match=reason):
        admit(store, task, approval, keys)
    assert store.commits == 0

def test_duplicate_task_and_replayed_approval_are_rejected():
    task, approval, keys = make_signature()
    store = MemoryStore()
    admit(store, task, approval, keys)
    with pytest.raises(AdmissionError, match="already_exists"):
        admit(store, task, approval, keys)
    assert store.commits == 1

def test_catalog_must_explicitly_allow_execution():
    task, approval, keys = make_signature()
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="not_approved"):
        admit(store, task, approval, keys, catalog=make_catalog(False))
    assert store.commits == 0

def test_base_sha_mismatch_blocks_admission():
    task, approval, keys = make_signature()
    store = MemoryStore()
    with pytest.raises(AdmissionError, match="base_sha_mismatch"):
        admit(store, task, approval, keys, base="b" * 40)
    assert store.commits == 0

def test_approval_replay_id_is_rejected_across_distinct_tasks():
    task, approval, keys = make_signature()
    store = MemoryStore()
    store.state["tasks"].append({**task, "task_id":"another-task",
        "status":"failed", "attempts":1, "max_attempts":1,
        "active_lease_id":None, "approval":approval})
    with pytest.raises(AdmissionError, match="replay_detected"):
        admit(store, task, approval, keys)
    assert store.commits == 0

def test_execution_approved_but_unselected_catalog_task_is_rejected():
    task, approval, keys = make_signature("task-refill-cli-test-20261102")
    store = MemoryStore()
    other_catalog = {"tasks": [{"id": task["task_id"], "instruction": INSTRUCTION,
        "allowed_paths": PATHS, "execution_approved": True}]}
    with pytest.raises(AdmissionError, match="not_in_three_worker_trial"):
        admit(store, task, approval, keys, catalog=other_catalog)
    assert store.commits == 0

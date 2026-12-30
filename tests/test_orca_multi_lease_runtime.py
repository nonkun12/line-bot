from datetime import datetime, timezone
from threading import Barrier, Lock

import pytest

from scripts.orca_multi_lease_queue import new_state, validate_state
from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict
from scripts.orca_multi_lease_runtime import run_parallel, MultiLeaseRuntimeError

BASE = "a" * 40
INSTRUCTION = "Improve isolated unit test coverage"
TASK_IDS = ["task-a", "task-b", "task-c"]


def make_task(task_id):
    import hashlib
    return {
        "task_id": task_id, "status": "queued", "base_sha": BASE,
        "attempts": 0, "max_attempts": 2, "active_lease_id": None,
        "allowed_paths": ["tests/"], "instruction_sha256": hashlib.sha256(INSTRUCTION.encode()).hexdigest(),
        "approval": {"task_id": task_id, "base_sha": BASE},
    }


class MemoryStore:
    def __init__(self):
        self.ref = "1" * 40
        self.state = new_state(tasks=[make_task(x) for x in TASK_IDS])
        self.lock = Lock()
    def load(self):
        with self.lock:
            return self.ref, self.state
    def commit(self, *, expected_ref_sha, new_state):
        with self.lock:
            if expected_ref_sha != self.ref:
                raise MultiLeaseStateConflict("multi_lease_ref_changed")
            validate_state(new_state)
            assert new_state["revision"] == self.state["revision"] + 1
            self.state = new_state
            self.ref = format(int(self.ref, 16) + 1, "040x")
            return self.ref
    def snapshot(self):
        return self.load()[1]


class Worker:
    def __init__(self, task, barrier, fail=False):
        self.task, self.barrier, self.fail = task, barrier, fail
    def run_claimed_task(self, *, task, instruction, allowed_paths):
        assert task["task_id"] == self.task["task_id"]
        assert instruction == INSTRUCTION and allowed_paths == ["tests/"]
        self.barrier.wait(timeout=5)
        if self.fail:
            raise RuntimeError("injected_worker_failure")
        return {"task_id": task["task_id"], "result": {"ok": True}}


def workers():
    return [{"owner": f"worker-{i}", "run_id": f"run-{i}",
             "source_run_id": "515000", "source_run_attempt": 1} for i in range(3)]


def test_three_workers_claim_and_execute_concurrently_with_independent_results():
    store = MemoryStore()
    barrier = Barrier(3)
    created = []
    def factory(task, lease, instruction, paths):
        created.append((task["task_id"], lease["lease_id"], tuple(paths)))
        return Worker(task, barrier)
    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda approval, task: True,
        worker_factory=factory, now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda task, receipt: {
            "status": "PASS", "produced_sha": BASE,
        },
    )
    assert result["claimed"] == 3
    assert len(created) == 3
    assert len({row[1] for row in created}) == 3
    assert {row["status"] for row in result["workers"].values()} == {"REVIEW_PENDING"}
    assert all(task["status"] == "review_pending" for task in store.state["tasks"])
    assert len(store.state["results"]) == 3
    assert result["patch_authorized"] is False and result["merge_deploy_authorized"] is False


def test_explicit_task_ids_skip_older_queued_children():
    store = MemoryStore()
    store.state["tasks"] = [make_task("old-a"), *store.state["tasks"]]
    barrier = Barrier(3)
    started = []
    def factory(task, lease, instruction, paths):
        started.append(task["task_id"])
        return Worker(task, barrier)
    result = run_parallel(
        store=store, workers=workers(), task_ids=TASK_IDS,
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda *_: True,
        worker_factory=factory, now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda *_: {"status": "PASS", "produced_sha": BASE},
    )
    assert result["claimed"] == 3
    assert set(started) == set(TASK_IDS)
    assert store.state["tasks"][0]["task_id"] == "old-a"
    assert store.state["tasks"][0]["status"] == "queued"
    assert store.state["tasks"][0]["attempts"] == 0


def test_one_worker_failure_isolated_and_not_retried():
    store = MemoryStore()
    barrier = Barrier(3)
    def factory(task, lease, instruction, paths):
        return Worker(task, barrier, fail=(task["task_id"] == "task-b"))
    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda approval, task: True,
        worker_factory=factory, now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda task, receipt: {"status": "PASS", "produced_sha": BASE},
    )
    statuses = {key: value["status"] for key, value in result["workers"].items()}
    assert statuses == {"task-a": "REVIEW_PENDING", "task-b": "FAILED", "task-c": "REVIEW_PENDING"}
    assert store.state["tasks"][1]["status"] == "failed"
    assert result["workers"]["task-b"]["failure_reason_code"] == "injected_worker_failure"
    assert store.state["tasks"][0]["attempts"] == 1
    assert len(store.state["results"]) == 3


def test_finalize_failure_exposes_safe_original_and_finalization_reason_codes():
    class FinalizeFailStore(MemoryStore):
        def __init__(self):
            super().__init__()
            self.commit_count = 0
            self.commit_count_lock = Lock()

        def commit(self, *, expected_ref_sha, new_state):
            with self.commit_count_lock:
                self.commit_count += 1
                # The first commit is the atomic claim. Reject every later
                # commit so every worker's finalization is deterministically
                # quarantined, independent of thread scheduling.
                if self.commit_count >= 2:
                    raise MultiLeaseStateConflict("multi_lease_ref_changed")
            return super().commit(expected_ref_sha=expected_ref_sha, new_state=new_state)

    store = FinalizeFailStore()
    barrier = Barrier(3)

    def factory(task, lease, instruction, paths):
        return Worker(task, barrier, fail=(task["task_id"] == "task-b"))

    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda approval, task: True,
        worker_factory=factory, now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda task, receipt: {"status": "PASS", "produced_sha": BASE},
    )
    failed = result["workers"]["task-b"]
    assert failed["status"] == "QUARANTINED"
    assert failed["failure_reason_code"] == "injected_worker_failure"
    assert failed["finalization_failure"] == "MultiLeaseStateConflict"
    assert failed["finalization_failure_reason_code"] == "multi_lease_ref_changed"
    assert {item["status"] for item in result["workers"].values()} == {"QUARANTINED"}
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_safe_failure_reason_code_preserves_only_machine_codes():
    from scripts.orca_multi_lease_runtime import _safe_failure_reason_code

    assert _safe_failure_reason_code(ValueError("runtime_state_invalid")) == "runtime_state_invalid"
    assert _safe_failure_reason_code(ValueError("ab")) == "unclassified"
    assert _safe_failure_reason_code(ValueError("")) == "unclassified"
    assert _safe_failure_reason_code(ValueError("invalid JSON input: /tmp/private.json")) == "unclassified"
    assert _safe_failure_reason_code(ValueError(None)) == "unclassified"


def test_invalid_worker_count_rejected_before_claim():
    store = MemoryStore()
    with pytest.raises(MultiLeaseRuntimeError, match="exact_worker_count"):
        run_parallel(
            store=store, workers=workers()[:2], catalog={"tasks": []},
            expected_base_sha=BASE, approval_verifier=lambda *_: True,
            worker_factory=lambda *_: None, max_workers=3,
        )
    assert store.state["revision"] == 0


def test_provisional_rea_receipts_keep_lease_active_and_preserve_patch():
    import base64
    import hashlib

    store = MemoryStore()
    barrier = Barrier(3)
    patch = b"diff --git a/tests/example.py b/tests/example.py\\n"
    encoded = base64.b64encode(patch).decode("ascii")

    class ProvisionalWorker:
        def run_claimed_task(self, *, task, instruction, allowed_paths):
            barrier.wait(timeout=5)
            return {
                "task_id": task["task_id"],
                "base_sha": task["base_sha"],
                "instruction_sha256": task["instruction_sha256"],
                "allowed_paths": allowed_paths,
                "result": {
                    "task_id": task["task_id"],
                    "base_sha": BASE,
                    "status": "BLOCKED",
                    "finalization_state": "PROVISIONAL",
                    "failure_reason": "rea_artifact_hold",
                    "produced_sha": BASE,
                    "run_nonce": "b" * 32,
                    "orca_lease": task["orca_lease"],
                },
                "patch_base64": encoded,
                "patch_sha256": hashlib.sha256(patch).hexdigest(),
                "changed_paths": ["tests/example.py"],
            }

    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda approval, task: True,
        worker_factory=lambda *args: ProvisionalWorker(), now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda *_: pytest.fail("provisional receipt must bypass final receipt validator"),
    )
    assert {row["status"] for row in result["workers"].values()} == {"PROVISIONAL_PENDING_REA"}
    assert all(row["rea_verification_required"] is True for row in result["workers"].values())
    assert all(row["patch_sha256"] == hashlib.sha256(patch).hexdigest() for row in result["workers"].values())
    assert all(base64.b64decode(row["patch_base64"]) == patch for row in result["workers"].values())
    assert all(task["status"] == "leased" for task in store.state["tasks"])
    assert len(store.state["leases"]) == 3
    assert store.state["results"] == []


def _signed_approval(task, private_key, *, now):
    import base64
    from datetime import timedelta
    from cryptography.hazmat.primitives import serialization
    from scripts.orca_approval_verifier import canonical_payload

    approval = {
        "schema_version": 1,
        "approval_id": "approval-" + task["task_id"],
        "task_id": task["task_id"],
        "base_sha": task["base_sha"],
        "allowed_paths": task["allowed_paths"],
        "instruction_sha256": task["instruction_sha256"],
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
        "key_id": "ephemeral-test-key",
        "signature": "",
    }
    approval["signature"] = base64.b64encode(
        private_key.sign(canonical_payload(approval))
    ).decode("ascii")
    return approval


@pytest.mark.parametrize("tamper_signature", [False, True])
def test_three_worker_claims_use_real_ed25519_signatures_before_any_worker_starts(tamper_signature):
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from scripts.orca_approval_verifier import build_ed25519_verifier

    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    private_key = Ed25519PrivateKey.generate()
    public_key = base64.b64encode(
        private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
    ).decode("ascii")
    store = MemoryStore()
    for task in store.state["tasks"]:
        task["approval"] = _signed_approval(task, private_key, now=now)
    if tamper_signature:
        store.state["tasks"][1]["approval"]["signature"] = base64.b64encode(b"\\x00" * 64).decode("ascii")

    barrier = Barrier(3)
    started = []
    def factory(task, lease, instruction, paths):
        started.append(task["task_id"])
        return Worker(task, barrier)

    verifier = build_ed25519_verifier(
        {"ephemeral-test-key": public_key},
        clock=lambda: now,
    )
    if tamper_signature:
        with pytest.raises(MultiLeaseRuntimeError, match="claim_rejected"):
            run_parallel(
                store=store, workers=workers(),
                catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
                expected_base_sha=BASE, approval_verifier=verifier,
                worker_factory=factory, now=now,
            )
        assert started == []
        assert store.state["revision"] == 0
        assert all(task["status"] == "queued" for task in store.state["tasks"])
    else:
        result = run_parallel(
            store=store, workers=workers(),
            catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
            expected_base_sha=BASE, approval_verifier=verifier,
            worker_factory=factory, now=now,
            receipt_validator=lambda task, receipt: {
                "status": "PASS", "produced_sha": BASE,
            },
        )
        assert result["claimed"] == 3
        assert len(started) == 3
        assert len(set(started)) == 3
        assert all(row["status"] == "REVIEW_PENDING" for row in result["workers"].values())
        assert result["patch_authorized"] is False
        assert result["merge_deploy_authorized"] is False


def test_no_change_with_uncommitted_patch_stays_pending_for_rea():
    import base64
    import hashlib

    store = MemoryStore()
    barrier = Barrier(3)
    patch = b"diff --git a/tests/generated.py b/tests/generated.py\\n+assert True\\n"
    encoded = base64.b64encode(patch).decode("ascii")

    class NoPublishWorker:
        def run_claimed_task(self, *, task, instruction, allowed_paths):
            barrier.wait(timeout=5)
            return {
                "task_id": task["task_id"],
                "base_sha": task["base_sha"],
                "instruction_sha256": task["instruction_sha256"],
                "allowed_paths": allowed_paths,
                "result": {"task_id": task["task_id"], "status": "NO_CHANGE",
                           "produced_sha": BASE, "run_nonce": "c" * 32},
                "patch_base64": encoded,
                "patch_sha256": hashlib.sha256(patch).hexdigest(),
                "changed_paths": ["tests/generated.py"],
            }

    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda *_: True,
        worker_factory=lambda *args: NoPublishWorker(),
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda *_: {"status": "NO_CHANGE", "produced_sha": BASE},
    )

    assert {row["status"] for row in result["workers"].values()} == {"PATCH_PENDING_REA"}
    assert all(row["result_status"] == "NO_CHANGE" for row in result["workers"].values())
    assert all(row["rea_verification_required"] is True for row in result["workers"].values())
    assert all(row["task_completion_authorized"] is False for row in result["workers"].values())
    assert all(row["patch_sha256"] == hashlib.sha256(patch).hexdigest()
               for row in result["workers"].values())
    assert all(base64.b64decode(row["patch_base64"]) == patch
               for row in result["workers"].values())
    assert all(task["status"] == "leased" for task in store.state["tasks"])
    assert store.state["results"] == []


def test_worker_factory_failure_releases_claim_without_spending_attempt():
    store = MemoryStore()
    def broken_factory(*_args):
        raise RuntimeError("worktree_setup_failed")
    result = run_parallel(
        store=store, workers=workers()[:1], task_ids=["task-a"],
        catalog={"tasks": [{"id": "task-a", "instruction": INSTRUCTION, "allowed_paths": ["tests/"]}]},
        expected_base_sha=BASE, approval_verifier=lambda *_: True,
        worker_factory=broken_factory, max_workers=1, now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        receipt_validator=lambda *_: {"status": "PASS", "produced_sha": BASE},
    )
    assert result["workers"]["task-a"]["status"] == "NOT_STARTED"
    assert result["workers"]["task-a"]["attempt_consumed"] is False
    task = next(row for row in store.state["tasks"] if row["task_id"] == "task-a")
    assert task["status"] == "queued"
    assert task["attempts"] == 0
    assert store.state["leases"] == {}
    assert store.state["results"][0]["status"] == "not_started"

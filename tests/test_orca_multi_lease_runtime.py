from datetime import datetime, timezone, timedelta
from threading import Barrier, Lock

import pytest

from scripts.orca_multi_lease_queue import new_state, validate_state, expire_leases, claim_batch, complete_lease, quarantine_lease, MultiLeaseError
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
        return {"task_id": task["task_id"], "result": {
            "ok": True, "run_nonce": task["orca_lease"]["run_nonce"],
        }}


def workers():
    return [{"owner": f"worker-{i}", "run_id": str(123456 + i), "run_attempt": 2} for i in range(3)]




def attestation_hooks(now=None, *, fail=False):
    import hashlib
    from scripts.trusted_receipt_attestation import canonical_json_bytes, envelope_sha256
    instant = now or datetime(2026, 12, 16, tzinfo=timezone.utc)
    issued = instant.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    expires = (instant + timedelta(minutes=10)).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def identity(task, lease, receipt):
        return {
            "schema_version": 1,
            "repository": "nonkun12/line-bot",
            "workflow_path": ".github/workflows/recovery-ai-trusted-attestor.yml",
            "workflow_ref": "refs/heads/main",
            "source_sha": task["base_sha"],
            "run_id": int(lease["run_id"]),
            "run_attempt": lease["run_attempt"],
            "task_id": task["task_id"],
            "logical_task_id": task["task_id"],
            "lease_id": lease["lease_id"],
            "owner": lease["owner"],
            "run_nonce": lease["run_nonce"],
            "result_sha256": hashlib.sha256(b"worker-result").hexdigest(),
            "receipt_sha256": hashlib.sha256(b"worker-receipt").hexdigest(),
            "rea_sha256": hashlib.sha256(b"rea-evidence").hexdigest(),
            "recovery_decision_sha256": hashlib.sha256(b"recovery-decision").hexdigest(),
            "approval_sha256": hashlib.sha256(b"approval").hexdigest(),
            "issued_at": issued,
            "expires_at": expires,
        }

    def envelope(task, lease, receipt):
        return canonical_json_bytes(identity(task, lease, receipt))

    def signature(raw):
        if fail:
            raise RuntimeError("attestor_unavailable")
        return {
            "cryptographically_verified": True,
            "repository": "nonkun12/line-bot",
            "workflow_path": ".github/workflows/recovery-ai-trusted-attestor.yml",
            "workflow_ref": "refs/heads/main",
            "issuer": "https://token.actions.githubusercontent.com",
            "subject_sha256": envelope_sha256(raw),
        }

    return {
        "completion_attestation_envelope_provider": envelope,
        "completion_attestation_identity_provider": identity,
        "completion_attestation_signature_verifier": signature,
        "completion_attestation_replay_guard": lambda _repo, _nonce: not fail,
    }


def test_missing_completion_attestation_dependencies_fail_before_claim_or_worker_start():
    store = MemoryStore()
    started = []
    with pytest.raises(MultiLeaseRuntimeError, match="completion_attestation_dependencies_required"):
        run_parallel(
            store=store, workers=workers(),
            catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
            expected_base_sha=BASE, approval_verifier=lambda *_: True,
            worker_factory=lambda *args: started.append(args),
        )
    assert started == []
    assert store.state["revision"] == 0
    assert all(task["status"] == "queued" for task in store.state["tasks"])


@pytest.mark.parametrize("verifier_mode", ["reject", "raise"])
def test_unverified_completion_is_durably_quarantined_and_cannot_expire_into_reclaim(verifier_mode):
    store = MemoryStore()
    barrier = Barrier(3)

    def verifier(task, lease, receipt):
        assert task["task_id"] == lease["task_id"]
        assert task["orca_lease"]["lease_id"] == lease["lease_id"]
        assert task["orca_lease"]["owner"] == lease["owner"]
        assert task["orca_lease"]["run_id"] == lease["run_id"]
        assert task["orca_lease"]["run_nonce"] == lease["run_nonce"]
        assert task["orca_lease"]["execution_attempt"] == lease["execution_attempt"]
        assert task["orca_lease"]["run_attempt"] == lease["run_attempt"]
        if verifier_mode == "raise":
            raise RuntimeError("attestor_unavailable")
        return False

    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda *_: True,
        worker_factory=lambda task, lease, instruction, paths: Worker(task, barrier),
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        **attestation_hooks(datetime(2026, 12, 16, tzinfo=timezone.utc), fail=True),
        receipt_validator=lambda task, receipt: {"status": "PASS", "produced_sha": BASE},
    )
    assert {row["status"] for row in result["workers"].values()} == {"QUARANTINED"}
    assert all(task["status"] == "quarantined" for task in store.state["tasks"])
    assert all(task["quarantine_reason"] in {
        "completion_attestation_verification_failed",
        "completion_attestation_not_verified",
    } for task in store.state["tasks"])
    assert store.state["results"] == []
    assert len(store.state["leases"]) == 3
    with pytest.raises(MultiLeaseError, match="quarantined_lease_requires_manual_recovery"):
        expire_leases(
            store.state, expected_revision=store.state["revision"],
            now=datetime(2026, 12, 16, tzinfo=timezone.utc) + timedelta(minutes=16),
        )
    assert all(task["status"] == "quarantined" for task in store.state["tasks"])
    assert len(store.state["leases"]) == 3
    with pytest.raises(MultiLeaseError, match="queue_empty"):
        claim_batch(
            store.state, expected_revision=store.state["revision"],
            workers=[{"owner": "replacement", "run_id": "replacement-run", "run_attempt": 1}],
            approval_verifier=lambda *_: True, task_validator=lambda *_: True,
            now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        )
    frozen_lease = next(iter(store.state["leases"].values()))
    with pytest.raises(MultiLeaseError, match="task_not_in_leased_state"):
        complete_lease(
            store.state, expected_revision=store.state["revision"],
            lease_id=frozen_lease["lease_id"], owner=frozen_lease["owner"],
            run_id=frozen_lease["run_id"], base_sha=frozen_lease["base_sha"],
            evidence_sha256="a" * 64,
            now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        )




def test_worker_result_with_foreign_lease_nonce_is_quarantined():
    store = MemoryStore()
    barrier = Barrier(3)

    class WrongNonceWorker(Worker):
        def run_claimed_task(self, *, task, instruction, allowed_paths):
            barrier.wait(timeout=5)
            return {
                "task_id": task["task_id"],
                "result": {"run_nonce": "0" * 32},
            }

    result = run_parallel(
        store=store, workers=workers(),
        catalog={"tasks": [{"id": x, "instruction": INSTRUCTION, "allowed_paths": ["tests/"]} for x in TASK_IDS]},
        expected_base_sha=BASE, approval_verifier=lambda *_: True,
        worker_factory=lambda task, lease, instruction, paths: WrongNonceWorker(task, barrier),
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        **attestation_hooks(datetime(2026, 12, 16, tzinfo=timezone.utc)),
        receipt_validator=lambda *_: {"status": "PASS", "produced_sha": BASE},
    )
    assert {row["status"] for row in result["workers"].values()} == {"QUARANTINED"}
    assert all(task["status"] == "quarantined" for task in store.state["tasks"])
    assert len(store.state["leases"]) == 3
    assert store.state["results"] == []


def test_expired_unresolved_multi_lease_is_quarantined_not_reclaimed():
    store = MemoryStore()
    claimed, leases = claim_batch(
        store.state, expected_revision=store.state["revision"],
        workers=workers(), approval_verifier=lambda *_: True,
        task_validator=lambda *_: True,
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
    )
    frozen = expire_leases(
        claimed, expected_revision=claimed["revision"],
        now=datetime(2026, 12, 16, tzinfo=timezone.utc) + timedelta(minutes=16),
    )
    assert all(task["status"] == "quarantined" for task in frozen["tasks"])
    assert all(task["quarantine_reason"] == "lease_expired_unresolved" for task in frozen["tasks"])
    assert len(frozen["leases"]) == 3
    with pytest.raises(MultiLeaseError, match="queue_empty"):
        claim_batch(
            frozen, expected_revision=frozen["revision"],
            workers=[{"owner": "replacement", "run_id": "replacement-run"}],
            approval_verifier=lambda *_: True, task_validator=lambda *_: True,
            now=datetime(2026, 12, 16, tzinfo=timezone.utc) + timedelta(minutes=17),
        )


def test_attestation_failure_can_quarantine_multi_lease_after_expiry():
    store = MemoryStore()
    claimed, leases = claim_batch(
        store.state, expected_revision=store.state["revision"],
        workers=workers(), approval_verifier=lambda *_: True,
        task_validator=lambda *_: True,
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
    )
    lease = leases[0]
    frozen = quarantine_lease(
        claimed, expected_revision=claimed["revision"],
        lease_id=lease["lease_id"], owner=lease["owner"],
        run_id=lease["run_id"], base_sha=lease["base_sha"],
        reason="completion_attestation_not_verified",
        now=datetime(2026, 12, 16, tzinfo=timezone.utc) + timedelta(minutes=16),
    )
    task = next(row for row in frozen["tasks"] if row["task_id"] == lease["task_id"])
    assert task["status"] == "quarantined"
    assert task["quarantine_reason"] == "completion_attestation_not_verified"
    assert task["active_lease_id"] == lease["lease_id"]
    assert lease["lease_id"] in frozen["leases"]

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
        **attestation_hooks(datetime(2026, 12, 16, tzinfo=timezone.utc)),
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
        **attestation_hooks(datetime(2026, 12, 16, tzinfo=timezone.utc)),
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
            **attestation_hooks(datetime(2026, 12, 16, tzinfo=timezone.utc)),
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
                    "run_nonce": task["orca_lease"]["run_nonce"],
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
        **attestation_hooks(datetime(2026, 12, 16, tzinfo=timezone.utc)),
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
                **attestation_hooks(now),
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
            **attestation_hooks(now),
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

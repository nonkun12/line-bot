import copy
import base64
import hashlib
import pytest
from datetime import datetime, timedelta, timezone
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from scripts.orca_approval_verifier import canonical_payload
from scripts.orca_multi_lease_admit import admit_batch, AdmissionError
from scripts.orca_multi_lease_queue import validate_state, claim_batch, fail_lease

from scripts.orca_multi_lease_recovery import (
    PARENT_TASK_IDS, RecoveryReadmissionError, build_recovery_child_catalog,
    build_recovery_readback, verify_recovery_hold_readback,
)
from scripts.orca_multi_lease_queue import new_state


def _state():
    state = new_state()
    for index, task_id in enumerate(PARENT_TASK_IDS):
        lease_id = f"{index + 1:064x}"
        digest = f"{index + 11:064x}"
        state["tasks"].append({
            "task_id": task_id, "base_sha": "a" * 40,
            "allowed_paths": [f"tests/test_{index}.py"],
            "instruction_sha256": "b" * 64, "status": "failed",
            "attempts": 1, "max_attempts": 1, "active_lease_id": None,
            "approval": {"approval_id": f"old-{index}"},
        })
        state["results"].append({
            "lease_id": lease_id, "task_id": task_id, "owner": f"worker-{index}",
            "run_id": f"old-run:{index}", "base_sha": "a" * 40,
            "status": "failed", "attempt": 1, "evidence_sha256": digest,
            "source_repository": "nonkun12/line-bot", "source_run_id": "51699999999",
            "source_run_attempt": 1,
            "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
            "recorded_at": "2026-12-25T00:00:00Z",
            "recovery_ai_hold": {
                "decision": "HOLD", "reason_code": "worker_failure_receipt",
                "fingerprint": digest, "requires_human": True,
                "retry_authorized": False, "resume_authorized": False,
                "hold_clear_authorized": False, "execution_authorized": False,
                "patch_authorized": False, "merge_deploy_authorized": False,
            },
        })
    return state


def _attestation(state):
    receipt = next(row for row in state["results"] if row.get("task_id") == PARENT_TASK_IDS[0])
    return {"repository": receipt["source_repository"], "run_id": receipt["source_run_id"],
            "run_attempt": str(receipt["source_run_attempt"]),
            "workflow": receipt["source_workflow"], "head_sha": state["results"][0]["base_sha"],
            "status": "completed"}


def _evidence(state):
    evidence, _ = build_recovery_readback(
        state=state, queue_ref_sha="1" * 40, repository="nonkun12/line-bot",
        source_run_attestation=_attestation(state))
    return evidence


def _hold(state):
    evidence, hold = build_recovery_readback(
        state=state, queue_ref_sha="1" * 40, repository="nonkun12/line-bot",
        source_run_attestation=_attestation(state))
    assert verify_recovery_hold_readback(evidence=evidence, hold=hold, state=state)
    return hold


def _catalog():
    return {"version": 1, "tasks": [{
        "id": task_id, "execution_approved": True,
        "instruction": f"Add a regression test for {task_id}",
        "allowed_paths": [f"tests/{index}.py"],
    } for index, task_id in enumerate(PARENT_TASK_IDS)]}


def test_builds_three_fresh_child_ids_with_exact_immutable_hold_lineage():
    state = _state()
    before = copy.deepcopy(state)
    catalog = _catalog()
    updated, children = build_recovery_child_catalog(
        state=state, catalog=catalog, run_id="51699999999", run_attempt=1,
        recovery_hold=_hold(state), evidence=_evidence(state), source_run_attestation=_attestation(state),
    )
    assert len(children) == 3
    assert {row["parent_task_id"] for row in children} == set(PARENT_TASK_IDS)
    assert all(row["task_id"] == row["parent_task_id"] + "-r51699999999a1"
               for row in children)
    assert len({row["source_lease_id"] for row in children}) == 3
    assert len({row["source_evidence_sha256"] for row in children}) == 3
    assert len(updated["tasks"]) == 6
    assert state == before
    assert all(row["recovery_requires_human_approval"] is True
               for row in updated["tasks"][3:])
    assert all(
        f"recovery_decision_fingerprint={task['recovery_decision_fingerprint']}" in task["instruction"]
        for task in updated["tasks"][3:]
    )


@pytest.mark.parametrize("mutation", [
    lambda hold: hold.update(retry_authorized=True),
    lambda hold: hold.update(requires_human=False),
    lambda hold: hold.update(fingerprint="0" * 64),
    lambda hold: hold.update(execution_authorized=True),
    lambda hold: hold.update(patch_authorized=True),
    lambda hold: hold.update(merge_deploy_authorized=True),
])
def test_rejects_recovery_receipt_without_valid_human_hold(mutation):
    state = _state()
    valid_hold = _hold(state)
    mutation(state["results"][0]["recovery_ai_hold"])
    with pytest.raises(RecoveryReadmissionError):
        build_recovery_child_catalog(state=state, catalog=_catalog(), run_id="51700000000",
                                     run_attempt=1, recovery_hold=valid_hold, evidence=_evidence(_state()), source_run_attestation=_attestation(_state()))



def test_readback_rejects_github_head_sha_different_from_receipt_base_sha():
    state = _state()
    attestation = _attestation(state)
    attestation["head_sha"] = "c" * 40
    with pytest.raises(RecoveryReadmissionError, match="recovery_source_head_sha_mismatch"):
        build_recovery_readback(
            state=state, queue_ref_sha="1" * 40, repository="nonkun12/line-bot",
            source_run_attestation=attestation)


def test_readback_rejects_tampered_recovery_hold_digest():
    state = _state()
    evidence, hold = build_recovery_readback(
        state=state, queue_ref_sha="1" * 40, repository="nonkun12/line-bot",
        source_run_attestation=_attestation(state))
    tampered = copy.deepcopy(hold)
    tampered["evidence_sha256"] = "0" * 64
    with pytest.raises(RecoveryReadmissionError, match="readback_digest_or_content_mismatch"):
        verify_recovery_hold_readback(evidence=evidence, hold=tampered, state=state)


def test_rejects_nonfailed_parent_and_duplicate_child_id():
    state = _state()
    state["tasks"][1]["status"] = "queued"
    valid_hold = _hold(_state())
    with pytest.raises(RecoveryReadmissionError, match="recovery_parent_not_terminal_failed"):
        build_recovery_child_catalog(state=state, catalog=_catalog(), run_id="51700000001",
                                     run_attempt=1, recovery_hold=valid_hold, evidence=_evidence(_state()), source_run_attestation=_attestation(_state()))
    state = _state()
    state["tasks"].append({
        "task_id": PARENT_TASK_IDS[0] + "-r51700000002a1",
        "base_sha": "a" * 40, "allowed_paths": ["tests/child.py"],
        "instruction_sha256": "c" * 64, "status": "failed",
        "attempts": 1, "max_attempts": 1, "active_lease_id": None,
    })
    valid_hold = _hold(_state())
    with pytest.raises(RecoveryReadmissionError, match="child_task_id_already_exists"):
        build_recovery_child_catalog(state=state, catalog=_catalog(), run_id="51700000002",
                                     run_attempt=1, recovery_hold=valid_hold, evidence=_evidence(_state()), source_run_attestation=_attestation(_state()))


class _MemoryStore:
    def __init__(self, state):
        self.ref = "1" * 40
        self.state = copy.deepcopy(state)
        self.commits = 0

    def load(self):
        return self.ref, copy.deepcopy(self.state)

    def commit(self, *, expected_ref_sha, new_state):
        assert expected_ref_sha == self.ref
        validate_state(new_state)
        self.state = copy.deepcopy(new_state)
        self.ref = format(int(self.ref, 16) + 1, "040x")
        self.commits += 1
        return self.ref


def test_admission_appends_child_tasks_and_preserves_failed_parent_receipts(monkeypatch):
    monkeypatch.setattr(
        "scripts.orca_github_run_provenance.authenticate_parent_source_run",
        lambda state, token, repository: _attestation(state),
    )
    state = _state()
    original_parents = copy.deepcopy(state["tasks"])
    recovery_evidence, recovery_hold = build_recovery_readback(
        state=state, queue_ref_sha="1" * 40, repository="nonkun12/line-bot",
        source_run_attestation=_attestation(state))
    assert verify_recovery_hold_readback(evidence=recovery_evidence, hold=recovery_hold, state=state)
    catalog, children = build_recovery_child_catalog(
        state=state, catalog=_catalog(), run_id="51700000003", run_attempt=1,
        recovery_hold=recovery_hold, evidence=recovery_evidence, source_run_attestation=_attestation(state),
    )
    tasks, approvals, public_keys = [], [], {}
    now = datetime.now(timezone.utc)
    for index, child in enumerate(children):
        entry = next(row for row in catalog["tasks"] if row["id"] == child["task_id"])
        task = {
            "task_id": child["task_id"], "base_sha": "c" * 40,
            "allowed_paths": entry["allowed_paths"],
            "instruction_sha256": hashlib.sha256(entry["instruction"].encode()).hexdigest(),
        }
        private = Ed25519PrivateKey.generate()
        public_keys[f"recovery-key-{index}"] = base64.b64encode(
            private.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")
        approval = {
            "schema_version": 1, "approval_id": f"fresh-recovery-approval-{index}",
            "task_id": task["task_id"], "base_sha": task["base_sha"],
            "allowed_paths": task["allowed_paths"],
            "instruction_sha256": task["instruction_sha256"],
            "issued_at": now.isoformat().replace("+00:00", "Z"),
            "expires_at": (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"),
            "key_id": f"recovery-key-{index}", "signature": "",
        }
        approval["signature"] = base64.b64encode(
            private.sign(canonical_payload(approval))
        ).decode("ascii")
        tasks.append(task)
        approvals.append(approval)

    stale_store = _MemoryStore(state)
    with pytest.raises(AdmissionError, match="recovery_source_queue_snapshot_stale"):
        admit_batch(
            tasks=tasks, approvals=approvals, catalog=catalog,
            expected_base_sha="c" * 40, public_keys=public_keys, store=stale_store,
            expected_queue_ref_sha="0" * 40, expected_queue_revision=0,
        )
    assert stale_store.commits == 0

    store = _MemoryStore(state)
    admit_batch(
        tasks=tasks, approvals=approvals, catalog=catalog,
        expected_base_sha="c" * 40, public_keys=public_keys, store=store,
        expected_queue_ref_sha="1" * 40, expected_queue_revision=0,
        github_token="test-token", repository="nonkun12/line-bot",
    )
    assert store.commits == 1
    assert store.state["tasks"][:3] == original_parents
    queued = [row for row in store.state["tasks"] if row["status"] == "queued"]
    assert {row["task_id"] for row in queued} == {row["task_id"] for row in children}
    assert all(row["recovery_human_approved_readmission"] is True for row in queued)
    assert all(row["recovery_evidence_sha256"] == recovery_hold["evidence_sha256"] for row in queued)
    assert all(row["recovery_source_evidence_sha256"] == next(
        child["source_evidence_sha256"] for child in children
        if child["task_id"] == row["task_id"]
    ) for row in queued)

    now = datetime.now(timezone.utc)
    workers = [{
        "owner": f"recovery-worker-{index}",
        "run_id": f"fresh-run:{index}",
        "source_run_id": "51700000003",
        "source_run_attempt": 1,
        "source_workflow": ".github/workflows/orca-three-worker-goal-runtime.yml",
        "source_repository": "nonkun12/line-bot",
    } for index in range(1, 4)]
    claimed_state, leases = claim_batch(
        store.state, expected_revision=store.state["revision"], workers=workers,
        approval_verifier=lambda approval, task: True,
        task_validator=lambda task: True, max_claims=3, lease_seconds=900, now=now,
    )
    for index, lease in enumerate(leases, start=1):
        claimed_state = fail_lease(
            claimed_state, expected_revision=claimed_state["revision"],
            lease_id=lease["lease_id"], owner=lease["owner"], run_id=lease["run_id"],
            base_sha=lease["base_sha"], evidence_sha256=f"{index + 30:064x}", now=now,
        )
    child_receipts = [row for row in claimed_state["results"]
                      if row.get("recovery_parent_task_id") in PARENT_TASK_IDS]
    assert len(child_receipts) == 3
    assert all(row["recovery_human_approved_readmission"] is True
               for row in child_receipts)
    assert all(row["recovery_source_lease_id"] for row in child_receipts)
    assert all(row["recovery_source_evidence_sha256"] for row in child_receipts)


def test_repair_authorization_parent_revalidation_accepts_real_three_parent_hold(monkeypatch):
    from scripts.orca_repair_child_authorization import _validate_parent_recovery_evidence
    from scripts.orca_github_run_provenance import authenticate_parent_source_run

    state = _state()
    monkeypatch.setattr(
        "scripts.orca_github_run_provenance.authenticate_parent_source_run",
        lambda state, token, repository: _attestation(state),
    )
    queue_ref_sha = "1" * 40
    _, hold = build_recovery_readback(
        state=state, queue_ref_sha=queue_ref_sha, repository="nonkun12/line-bot",
        source_run_attestation=_attestation(state))
    expected = {
        "parent_task_id": PARENT_TASK_IDS[0],
        "source_evidence_sha256": state["results"][0]["evidence_sha256"],
        "recovery_evidence_sha256": hold["evidence_sha256"],
    }

    _validate_parent_recovery_evidence(
        state=state, queue_ref_sha=queue_ref_sha, expected=expected)

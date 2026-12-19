from datetime import datetime, timezone

import pytest

from scripts.orca_multi_lease_queue import MultiLeaseError, claim_batch, new_state
from scripts.orca_multi_lease_completion import (
    complete_review_pending,
    record_review_pending,
)

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)
BASE = "a" * 40
PRODUCED = "b" * 40
DIGEST = "c" * 64
NONCE = "d" * 32


def claimed_state():
    task = {
        "task_id": "task-1",
        "logical_task_id": "logical-1",
        "status": "queued",
        "base_sha": BASE,
        "attempts": 0,
        "max_attempts": 2,
        "active_lease_id": None,
        "approval": {"task_id": "task-1", "base_sha": BASE},
    }
    state, leases = claim_batch(
        new_state(tasks=[task]),
        expected_revision=0,
        workers=[{"owner": "worker-1", "run_id": "worker-run-1"}],
        approval_verifier=lambda *_: True,
        task_validator=lambda *_: True,
        now=NOW,
    )
    return state, leases[0]


def evidence():
    return {
        "repository": "nonkun12/line-bot",
        "logical_task_id": "logical-1",
        "produced_sha": PRODUCED,
        "run_nonce": NONCE,
        "source_run_id": "candidate-run-10",
        "source_attempt": 2,
        "verification_run_id": "verify-run-20",
        "verification_attempt": 1,
        "candidate_evidence_sha256": "e" * 64,
        "verification_evidence_sha256": "f" * 64,
    }


def pending():
    state, lease = claimed_state()
    state = record_review_pending(
        state,
        expected_revision=state["revision"],
        lease_id=lease["lease_id"],
        owner=lease["owner"],
        run_id=lease["run_id"],
        base_sha=BASE,
        evidence=evidence(),
        now=NOW,
    )
    return state, lease


def attestation(lease):
    return {
        "repository": "nonkun12/line-bot",
        "task_id": "task-1",
        "logical_task_id": "logical-1",
        "source_sha": BASE,
        "produced_sha": PRODUCED,
        "run_nonce": NONCE,
        "lease_id": lease["lease_id"],
        "owner": lease["owner"],
        "run_id": lease["run_id"],
        "source_run_id": "candidate-run-10",
        "source_attempt": 2,
        "verification_run_id": "verify-run-20",
        "verification_attempt": 1,
        "candidate_evidence_sha256": "e" * 64,
        "verification_evidence_sha256": "f" * 64,
        "lease_attempt": 1,
        "review_evidence_sha256": "0" * 64,
    }


def test_record_review_pending_releases_lease_and_persists_bound_evidence():
    state, lease = claimed_state()
    pending_state = record_review_pending(
        state,
        expected_revision=state["revision"],
        lease_id=lease["lease_id"],
        owner=lease["owner"],
        run_id=lease["run_id"],
        base_sha=BASE,
        evidence=evidence(),
        now=NOW,
    )
    assert pending_state["tasks"][0]["status"] == "review_pending"
    assert pending_state["tasks"][0]["active_lease_id"] is None
    assert pending_state["leases"] == {}
    row = pending_state["results"][0]
    assert row["review_evidence"]["lease_id"] == lease["lease_id"]
    assert row["review_evidence"]["produced_sha"] == PRODUCED
    assert row["evidence_sha256"] == pending_state["tasks"][0]["review_evidence_sha256"]


def test_complete_review_pending_requires_exact_verified_attestation_and_consumes_nonce():
    state, lease = pending()
    supplied_attestation = attestation(lease)
    supplied_attestation["review_evidence_sha256"] = state["tasks"][0]["review_evidence_sha256"]
    done = complete_review_pending(
        state,
        expected_revision=state["revision"],
        repository="nonkun12/line-bot",
        task_id="task-1",
        lease_id=lease["lease_id"],
        attestation=supplied_attestation,
        attestation_verifier=lambda supplied, expected: supplied == expected,
        now=NOW,
    )
    assert done["tasks"][0]["status"] == "done"
    assert done["consumed_completion_nonces"] == [NONCE]
    assert done["completion_receipts"][0]["lease_id"] == lease["lease_id"]
    assert state["tasks"][0]["status"] == "review_pending"
    assert state.get("consumed_completion_nonces") is None


@pytest.mark.parametrize("field,value,error", [
    ("produced_sha", "0" * 40, "binding_mismatch"),
    ("lease_id", "0" * 64, "binding_mismatch"),
    ("run_nonce", "0" * 32, "binding_mismatch"),
    ("source_attempt", 99, "binding_mismatch"),
    ("verification_evidence_sha256", "0" * 64, "binding_mismatch"),
])
def test_attestation_substitution_is_rejected(field, value, error):
    state, lease = pending()
    supplied = attestation(lease)
    supplied["review_evidence_sha256"] = state["tasks"][0]["review_evidence_sha256"]
    supplied[field] = value
    with pytest.raises(MultiLeaseError, match=error):
        complete_review_pending(
            state,
            expected_revision=state["revision"],
            repository="nonkun12/line-bot",
            task_id="task-1",
            lease_id=lease["lease_id"],
            attestation=supplied,
            attestation_verifier=lambda *_: True,
            now=NOW,
        )


def test_false_or_failing_verifier_and_replay_fail_closed():
    state, lease = pending()
    supplied_attestation = attestation(lease)
    supplied_attestation["review_evidence_sha256"] = state["tasks"][0]["review_evidence_sha256"]
    args = dict(
        expected_revision=state["revision"],
        repository="nonkun12/line-bot",
        task_id="task-1",
        lease_id=lease["lease_id"],
        attestation=supplied_attestation,
        now=NOW,
    )
    with pytest.raises(MultiLeaseError, match="not_verified"):
        complete_review_pending(state, **args, attestation_verifier=lambda *_: False)
    with pytest.raises(MultiLeaseError, match="verification_failed"):
        complete_review_pending(state, **args, attestation_verifier=lambda *_: (_ for _ in ()).throw(RuntimeError()))
    done = complete_review_pending(state, **args, attestation_verifier=lambda *_: True)
    with pytest.raises(MultiLeaseError, match="not_review_pending"):
        complete_review_pending(done, **{**args, "expected_revision": done["revision"]},
                               attestation_verifier=lambda *_: True)


@pytest.mark.parametrize("flag", ["global_hold", "emergency_stop"])
def test_hold_blocks_both_transitions(flag):
    state, lease = claimed_state()
    state[flag] = True
    with pytest.raises(MultiLeaseError, match="active"):
        record_review_pending(
            state, expected_revision=state["revision"], lease_id=lease["lease_id"],
            owner=lease["owner"], run_id=lease["run_id"], base_sha=BASE,
            evidence=evidence(), now=NOW,
        )


def test_review_pending_requires_valid_evidence_and_exact_lease():
    state, lease = claimed_state()
    with pytest.raises(MultiLeaseError, match="nonce_invalid"):
        record_review_pending(
            state, expected_revision=state["revision"], lease_id=lease["lease_id"],
            owner=lease["owner"], run_id=lease["run_id"], base_sha=BASE,
            evidence={**evidence(), "run_nonce": "bad"}, now=NOW,
        )
    with pytest.raises(MultiLeaseError, match="owner_or_run_mismatch"):
        record_review_pending(
            state, expected_revision=state["revision"], lease_id=lease["lease_id"],
            owner="attacker", run_id=lease["run_id"], base_sha=BASE,
            evidence=evidence(), now=NOW,
        )


def test_completion_nonce_is_globally_one_time_across_tasks():
    tasks = [
        {
            "task_id": f"task-{index}",
            "logical_task_id": f"logical-{index}",
            "status": "queued",
            "base_sha": BASE,
            "attempts": 0,
            "max_attempts": 2,
            "active_lease_id": None,
            "approval": {"task_id": f"task-{index}", "base_sha": BASE},
        }
        for index in (1, 2)
    ]
    state, leases = claim_batch(
        new_state(tasks=tasks),
        expected_revision=0,
        workers=[
            {"owner": "worker-1", "run_id": "run-1"},
            {"owner": "worker-2", "run_id": "run-2"},
        ],
        approval_verifier=lambda *_: True,
        task_validator=lambda *_: True,
        now=NOW,
    )
    for index, lease in enumerate(leases, start=1):
        state = record_review_pending(
            state, expected_revision=state["revision"],
            lease_id=lease["lease_id"], owner=lease["owner"],
            run_id=lease["run_id"], base_sha=BASE,
            evidence={**evidence(), "logical_task_id": f"logical-{index}"},
            now=NOW,
        )
    first = attestation(leases[0])
    first["review_evidence_sha256"] = next(
        row["evidence_sha256"] for row in state["results"] if row["task_id"] == "task-1"
    )
    state = complete_review_pending(
        state, expected_revision=state["revision"],
        repository="nonkun12/line-bot", task_id="task-1",
        lease_id=leases[0]["lease_id"], attestation=first,
        attestation_verifier=lambda *_: True, now=NOW,
    )
    second = attestation(leases[1])
    second["task_id"] = "task-2"
    second["logical_task_id"] = "logical-2"
    second["owner"] = leases[1]["owner"]
    second["run_id"] = leases[1]["run_id"]
    second["lease_id"] = leases[1]["lease_id"]
    second["review_evidence_sha256"] = next(
        row["evidence_sha256"] for row in state["results"] if row["task_id"] == "task-2"
    )
    with pytest.raises(MultiLeaseError, match="completion_nonce_replayed"):
        complete_review_pending(
            state, expected_revision=state["revision"],
            repository="nonkun12/line-bot", task_id="task-2",
            lease_id=leases[1]["lease_id"], attestation=second,
            attestation_verifier=lambda *_: True, now=NOW,
        )

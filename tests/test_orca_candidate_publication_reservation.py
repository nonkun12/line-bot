from datetime import datetime, timezone

import pytest

from scripts.orca_candidate_publication_reservation import (
    CandidatePublicationReservationError,
    reserve_three_worker_candidate_publication,
)


BASE = "a" * 40
PRODUCED = "b" * 40
PATCH = "c" * 64


def fixture():
    candidates = []
    verified = []
    tasks = []
    leases = {}
    for index, task_id in enumerate(("task-alpha", "task-bravo", "task-charlie")):
        lease_id = str(index + 1) * 64
        branch = f"rea-candidate/12345/{task_id}"
        candidate = {
            "task_id": task_id,
            "candidate_branch": branch,
            "lease_id": lease_id,
            "patch_sha256": PATCH,
            "base_sha": BASE,
            "worker_produced_sha": PRODUCED,
            "changed_paths": [f"tests/{task_id}.py"],
        }
        candidates.append(candidate)
        verified.append({
            "task_id": task_id,
            "candidate_branch": branch,
            "lease_id": lease_id,
            "patch_sha256": PATCH,
            "candidate_publication_preflight_verified": True,
            "candidate_publication_authorized": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        })
        tasks.append({
            "task_id": task_id, "status": "leased", "base_sha": BASE,
            "attempts": 1, "max_attempts": 2, "active_lease_id": lease_id,
        })
        leases[lease_id] = {
            "lease_id": lease_id, "task_id": task_id,
            "owner": f"worker-{index}", "run_id": f"run-{index}",
            "base_sha": BASE, "expires_at": "2099-12-31T23:59:00Z",
            "attempt": 1, "execution_attempt": 1, "run_attempt": 2,
            "run_nonce": f"{index + 1:032x}",
        }
    plan = {
        "status": "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION",
        "source_run_id": 12345,
        "candidates": candidates,
    }
    preflight = {
        "status": "THREE_WORKER_PUBLICATION_PREFLIGHT_VERIFIED_PENDING_ATOMIC_RESERVATION",
        "source_run_id": 12345,
        "candidates": verified,
        "approval_ids_to_reserve": ["approval-a", "approval-b", "approval-c"],
        "candidate_publication_preflight_verified": True,
        "candidate_publication_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }
    state = {
        "schema_version": 1, "revision": 7,
        "global_hold": False, "emergency_stop": False,
        "tasks": tasks, "leases": leases, "results": [],
    }
    return state, plan, preflight


def test_reserves_all_three_approval_ids_in_one_revision_without_granting_authority():
    state, plan, preflight = fixture()
    result = reserve_three_worker_candidate_publication(
        state, candidate_plan=plan, preflight=preflight,
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
    )
    assert result["revision"] == 8
    assert result["consumed_candidate_publication_approval_ids"] == [
        "approval-a", "approval-b", "approval-c",
    ]
    assert len(result["candidate_publication_reservations"]) == 1
    reservation = next(iter(result["candidate_publication_reservations"].values()))
    assert reservation["status"] == "reserved"
    assert reservation["task_ids"] == ["task-alpha", "task-bravo", "task-charlie"]
    assert state.get("consumed_candidate_publication_approval_ids") is None
    assert state["revision"] == 7


def test_rejects_replay_without_mutating_state():
    state, plan, preflight = fixture()
    state["consumed_candidate_publication_approval_ids"] = ["approval-b"]
    before = repr(state)
    with pytest.raises(CandidatePublicationReservationError, match="approval_replay_rejected"):
        reserve_three_worker_candidate_publication(state, candidate_plan=plan, preflight=preflight)
    assert repr(state) == before


def test_rejects_missing_worker_before_any_reservation():
    state, plan, preflight = fixture()
    plan["candidates"].pop()
    before = repr(state)
    with pytest.raises(CandidatePublicationReservationError, match="exact_three_candidate_batch_required"):
        reserve_three_worker_candidate_publication(state, candidate_plan=plan, preflight=preflight)
    assert repr(state) == before


def test_rejects_stale_or_mismatched_lease():
    state, plan, preflight = fixture()
    plan["candidates"][0]["base_sha"] = "d" * 40
    with pytest.raises(CandidatePublicationReservationError, match="candidate_lease_not_active"):
        reserve_three_worker_candidate_publication(state, candidate_plan=plan, preflight=preflight)


def test_rejects_any_hold_or_stop():
    state, plan, preflight = fixture()
    state["global_hold"] = True
    with pytest.raises(CandidatePublicationReservationError, match="safety_stop_active"):
        reserve_three_worker_candidate_publication(state, candidate_plan=plan, preflight=preflight)


def test_rejects_verified_identity_tampering():
    state, plan, preflight = fixture()
    preflight["candidates"][1]["patch_sha256"] = "d" * 64
    with pytest.raises(CandidatePublicationReservationError, match="verified_candidate_binding_mismatch"):
        reserve_three_worker_candidate_publication(state, candidate_plan=plan, preflight=preflight)


def test_durable_reservation_confirms_cas_write_and_is_idempotent():
    from scripts.orca_candidate_publication_reservation import (
        reserve_three_worker_candidate_publication_durably,
    )

    class Store:
        def __init__(self, state):
            self.state = state
            self.ref = "a" * 40
            self.commits = 0
        def load(self):
            import copy
            return self.ref, copy.deepcopy(self.state)
        def commit(self, *, expected_ref_sha, new_state):
            assert expected_ref_sha == self.ref
            self.state = new_state
            self.ref = chr(ord("a") + self.commits + 1) * 40
            self.commits += 1
            return self.ref

    state, plan, preflight = fixture()
    store = Store(state)
    first = reserve_three_worker_candidate_publication_durably(
        store, candidate_plan=plan, preflight=preflight,
    )
    assert first["status"] == "THREE_WORKER_APPROVALS_RESERVED"
    assert first["idempotent"] is False
    assert store.commits == 1
    second = reserve_three_worker_candidate_publication_durably(
        store, candidate_plan=plan, preflight=preflight,
    )
    assert second["status"] == "THREE_WORKER_APPROVALS_RESERVED"
    assert second["idempotent"] is True
    assert store.commits == 1
    assert first["candidate_publication_authorized"] is False


def test_rejects_expired_worker_lease():
    state, plan, preflight = fixture()
    state["leases"]["1" * 64]["expires_at"] = "2026-12-15T23:59:00Z"
    with pytest.raises(CandidatePublicationReservationError, match="candidate_lease_not_active"):
        reserve_three_worker_candidate_publication(
            state, candidate_plan=plan, preflight=preflight,
            now=datetime(2026, 12, 16, tzinfo=timezone.utc),
        )


def test_reservation_transition_preserves_multi_lease_state_schema():
    from scripts.orca_multi_lease_queue import validate_state

    state, plan, preflight = fixture()
    result = reserve_three_worker_candidate_publication(
        state, candidate_plan=plan, preflight=preflight,
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
    )
    assert validate_state(result) is result


def test_verify_and_reserve_calls_signature_preflight_before_cas(monkeypatch):
    import copy
    import scripts.orca_candidate_publication_approval as approval_module
    from scripts.orca_candidate_publication_reservation import (
        verify_and_reserve_three_worker_candidate_publication,
    )

    state, plan, preflight = fixture()

    class Store:
        def __init__(self):
            self.state = state
            self.ref = "a" * 40
            self.commits = 0
        def load(self):
            return self.ref, copy.deepcopy(self.state)
        def commit(self, *, expected_ref_sha, new_state):
            assert expected_ref_sha == self.ref
            self.state = copy.deepcopy(new_state)
            self.ref = "b" * 40
            self.commits += 1
            return self.ref

    seen = {}
    def verify(*args, **kwargs):
        seen["called"] = True
        seen["consumed"] = kwargs["consumed_approval_ids"]
        return preflight

    monkeypatch.setattr(
        approval_module, "verify_three_worker_candidate_publication_batch", verify,
    )
    store = Store()
    result = verify_and_reserve_three_worker_candidate_publication(
        store,
        candidate_plan=plan,
        approvals_by_task={"task-alpha": {}, "task-bravo": {}, "task-charlie": {}},
        repository_full_name="owner/repo",
        source_event="workflow_dispatch",
        public_keys={"test-key": "unused"},
        now=datetime(2026, 12, 16, tzinfo=timezone.utc),
    )
    assert seen == {"called": True, "consumed": []}
    assert result["status"] == "THREE_WORKER_APPROVALS_RESERVED"
    assert store.commits == 1
    assert result["candidate_publication_authorized"] is False

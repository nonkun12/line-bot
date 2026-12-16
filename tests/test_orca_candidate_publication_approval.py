from __future__ import annotations

import base64
from datetime import datetime, timezone

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_candidate_publication_approval import (
    CandidatePublicationApprovalError,
    canonical_candidate_publication_payload,
    verify_candidate_publication_approval,
)


NOW = datetime(2026, 12, 16, 14, 0, tzinfo=timezone.utc)
CANDIDATE = {
    "task_id": "task-alpha",
    "lease_id": "1" * 64,
    "base_sha": "a" * 40,
    "worker_produced_sha": "b" * 40,
    "candidate_branch": "rea-candidate/12345/task-alpha",
    "patch_sha256": "c" * 64,
    "changed_paths": ["tests/test_worker.py"],
}


def signed():
    private = Ed25519PrivateKey.generate()
    public = private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    approval = {
        "schema": "orca-candidate-publication-v1",
        "approval_id": "candidate-approval-1",
        "action": "publish_rea_candidate",
        "repository_full_name": "nonkun12/line-bot",
        "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
        "source_event": "workflow_dispatch",
        "source_run_id": 12345,
        "task_id": "task-alpha",
        "lease_id": "1" * 64,
        "base_sha": "a" * 40,
        "worker_produced_sha": "b" * 40,
        "candidate_branch": "rea-candidate/12345/task-alpha",
        "patch_sha256": "c" * 64,
        "changed_paths": ["tests/test_worker.py"],
        "issued_at": "2026-12-16T13:59:00Z",
        "expires_at": "2026-12-16T14:20:00Z",
        "key_id": "ephemeral-test-key",
    }
    approval["signature"] = base64.b64encode(
        private.sign(canonical_candidate_publication_payload({**approval, "signature": ""}))
    ).decode("ascii")
    keys = {"ephemeral-test-key": base64.b64encode(
        public
    ).decode("ascii")}
    return approval, keys


def verify(approval, keys, *, candidate=CANDIDATE, **kwargs):
    return verify_candidate_publication_approval(
        approval, candidate, repository_full_name="nonkun12/line-bot",
        source_run_id=12345, source_event="workflow_dispatch",
        public_keys=keys, now=NOW, **kwargs,
    )


def test_exact_candidate_publication_approval_is_accepted_without_broad_authority():
    approval, keys = signed()
    assert verify(approval, keys) is True
    assert approval["action"] == "publish_rea_candidate"
    # The schema has no fields granting patch application, execution, merge, or deployment.


def test_signature_or_candidate_digest_tampering_is_rejected():
    approval, keys = signed()
    with pytest.raises(CandidatePublicationApprovalError, match="approval_signature_invalid"):
        verify({**approval, "signature": base64.b64encode(b"\\x00" * 64).decode("ascii")}, keys)
    with pytest.raises(CandidatePublicationApprovalError, match="candidate_digest_or_lease_mismatch"):
        verify(approval, keys, candidate={**CANDIDATE, "patch_sha256": "d" * 64})


def test_repository_run_task_branch_and_event_are_exactly_bound():
    approval, keys = signed()
    with pytest.raises(CandidatePublicationApprovalError, match="candidate_identity_mismatch"):
        verify({**approval, "repository_full_name": "attacker/repo"}, keys)
    with pytest.raises(CandidatePublicationApprovalError, match="candidate_identity_mismatch"):
        verify({**approval, "source_run_id": 12346}, keys)
    with pytest.raises(CandidatePublicationApprovalError, match="candidate_identity_mismatch"):
        verify({**approval, "candidate_branch": "rea-candidate/12345/other-task"}, keys)
    with pytest.raises(CandidatePublicationApprovalError, match="source_event_invalid"):
        verify_candidate_publication_approval(
            approval, CANDIDATE, repository_full_name="nonkun12/line-bot",
            source_run_id=12345, source_event="push", public_keys=keys, now=NOW,
        )


def test_expired_and_overlong_approvals_are_rejected():
    approval, keys = signed()
    expired = {**approval, "expires_at": "2026-12-16T13:59:59Z"}
    with pytest.raises(CandidatePublicationApprovalError, match="approval_expired_or_ttl_invalid"):
        verify(expired, keys)
    overlong = {**approval, "expires_at": "2026-12-16T15:00:00Z"}
    with pytest.raises(CandidatePublicationApprovalError, match="approval_expired_or_ttl_invalid"):
        verify(overlong, keys)


def test_replayed_approval_id_is_rejected():
    approval, keys = signed()
    with pytest.raises(CandidatePublicationApprovalError, match="approval_replay_rejected"):
        verify(approval, keys, consumed_approval_ids=["candidate-approval-1"])


def test_paths_must_be_exact_sorted_test_scope():
    approval, keys = signed()
    unsafe = {**approval, "changed_paths": ["scripts/worker.py"]}
    with pytest.raises(CandidatePublicationApprovalError, match="candidate_paths_invalid"):
        verify(unsafe, keys)


def test_candidate_sha_and_lease_identity_are_validated():
    approval, keys = signed()
    with pytest.raises(CandidatePublicationApprovalError, match="candidate_base_sha_invalid"):
        verify(approval, keys, candidate={**CANDIDATE, "base_sha": "bad"})


def test_three_worker_batch_preflight_requires_all_three_valid_signatures():
    from scripts.orca_candidate_publication_approval import verify_three_worker_candidate_publication_batch

    candidates = []
    approvals = {}
    keys = {}
    for index, task_id in enumerate(("task-alpha", "task-bravo", "task-charlie"), 1):
        candidate = {
            "task_id": task_id,
            "lease_id": f"{index:064x}",
            "base_sha": "a" * 40,
            "worker_produced_sha": f"{index:040x}",
            "candidate_branch": f"rea-candidate/12345/{task_id}",
            "patch_sha256": f"{index:064x}",
            "changed_paths": [f"tests/test_{task_id}.py"],
        }
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        approval = {
            "schema": "orca-candidate-publication-v1",
            "approval_id": f"approval-{index}",
            "action": "publish_rea_candidate",
            "repository_full_name": "nonkun12/line-bot",
            "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
            "source_event": "workflow_dispatch",
            "source_run_id": 12345,
            "task_id": task_id,
            "lease_id": candidate["lease_id"],
            "base_sha": candidate["base_sha"],
            "worker_produced_sha": candidate["worker_produced_sha"],
            "candidate_branch": candidate["candidate_branch"],
            "patch_sha256": candidate["patch_sha256"],
            "changed_paths": candidate["changed_paths"],
            "issued_at": "2026-12-16T13:59:00Z",
            "expires_at": "2026-12-16T14:20:00Z",
            "key_id": f"key-{index}",
        }
        approval["signature"] = base64.b64encode(
            private.sign(canonical_candidate_publication_payload({**approval, "signature": ""}))
        ).decode("ascii")
        candidates.append(candidate)
        approvals[task_id] = approval
        keys[f"key-{index}"] = base64.b64encode(public).decode("ascii")

    plan = {
        "status": "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION",
        "source_run_id": 12345,
        "candidates": candidates,
    }
    result = verify_three_worker_candidate_publication_batch(
        plan, approvals, repository_full_name="nonkun12/line-bot",
        source_event="workflow_dispatch", public_keys=keys, now=NOW,
    )
    assert result["status"] == "THREE_WORKER_PUBLICATION_PREFLIGHT_VERIFIED_PENDING_ATOMIC_RESERVATION"
    assert len(result["candidates"]) == 3
    assert len(result["approval_ids_to_reserve"]) == 3
    assert result["candidate_publication_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_three_worker_batch_preflight_fails_closed_without_partial_authorization():
    from scripts.orca_candidate_publication_approval import verify_three_worker_candidate_publication_batch

    approval, keys = signed()
    plan = {
        "status": "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION",
        "source_run_id": 12345,
        "candidates": [CANDIDATE, {**CANDIDATE, "task_id": "task-bravo", "candidate_branch": "rea-candidate/12345/task-bravo"}, {**CANDIDATE, "task_id": "task-charlie", "candidate_branch": "rea-candidate/12345/task-charlie"}],
    }
    approvals = {"task-alpha": approval}
    with pytest.raises(CandidatePublicationApprovalError, match="exact_three_candidate_batch_required"):
        verify_three_worker_candidate_publication_batch(
            plan, approvals, repository_full_name="nonkun12/line-bot",
            source_event="workflow_dispatch", public_keys=keys, now=NOW,
        )

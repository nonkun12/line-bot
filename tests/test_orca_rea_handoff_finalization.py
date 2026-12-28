from __future__ import annotations

import hashlib
import json

import pytest

from scripts import rea_candidate_dispatch_identity, rea_handoff_evidence
from scripts.orca_rea_handoff_finalization import (
    HandoffFinalizationError,
    build_review_handoff,
)

BASE_SHA = "a" * 40
PRODUCED_SHA = "b" * 40
NONCE = "c" * 32
DIFF_DIGEST = "d" * 64


def valid_inputs():
    candidate = {
        "task_id": "catalog-task-001",
        "base_sha": BASE_SHA,
        "produced_sha": PRODUCED_SHA,
        "run_nonce": NONCE,
        "orca_lease": {
            "lease_id": "e" * 64,
            "owner": "github-actions:nonkun12",
            "run_id": "900000000",
            "expires_at": "2026-12-11T02:00:00+00:00",
            "source_run_attempt": 1,
        },
    }
    receipt = {"run_id": 900000001, "run_attempt": 1}
    diff_scan = {"diff_sha256": DIFF_DIGEST}
    verification_run = {
        "id": 900000001,
        "run_attempt": 1,
        "path": ".github/workflows/rea-independent-verification.yml",
        "event": "workflow_dispatch",
        "head_branch": "rea-candidate/900000000",
        "head_sha": PRODUCED_SHA,
        "status": "completed",
        "conclusion": "success",
        "repository": {"full_name": "nonkun12/line-bot"},
    }
    source_run = {
        "id": 900000000,
        "path": ".github/workflows/distributed-autonomous-loop.yml",
        "head_branch": "main",
        "head_sha": BASE_SHA,
        "event": "workflow_dispatch",
        "status": "in_progress",
        "conclusion": None,
        "run_attempt": 1,
        "repository": {"full_name": "nonkun12/line-bot"},
    }
    return candidate, receipt, diff_scan, verification_run, source_run


def test_build_review_handoff_binds_exact_source_and_verifier(monkeypatch):
    monkeypatch.setattr(
        rea_candidate_dispatch_identity,
        "resolve_candidate_dispatch_base",
        lambda *args, **kwargs: BASE_SHA,
    )
    monkeypatch.setattr(
        rea_handoff_evidence,
        "validate_independent_diff_evidence",
        lambda *args, **kwargs: DIFF_DIGEST,
    )
    candidate, receipt, diff_scan, verification_run, source_run = valid_inputs()
    evidence = json.dumps(candidate, sort_keys=True) + "\n"

    handoff, unused = build_review_handoff(
        candidate=candidate,
        candidate_evidence=evidence,
        receipt=receipt,
        diff_scan=diff_scan,
        verification_run=verification_run,
        source_run=source_run,
        source_run_id=900000000,
        source_run_attempt=1,
        expected_repository="nonkun12/line-bot",
        candidate_parent_sha=BASE_SHA,
    )

    assert handoff["gate"] == "REVIEW_REQUIRED"
    assert handoff["task_id"] == candidate["task_id"]
    assert handoff["source_run_id"] == 900000000
    assert handoff["verification_run_id"] == 900000001
    assert handoff["candidate_evidence_sha256"] == hashlib.sha256(evidence.encode()).hexdigest()
    assert handoff["diff_scan_sha256"] == DIFF_DIGEST
    assert handoff["execution_authorized"] is False
    assert handoff["patch_authorized"] is False
    assert handoff["hold_clear_authorized"] is False
    assert handoff["merge_deploy_authorized"] is False


def test_build_review_handoff_rejects_verifier_branch_substitution(monkeypatch):
    monkeypatch.setattr(
        rea_candidate_dispatch_identity,
        "resolve_candidate_dispatch_base",
        lambda *args, **kwargs: BASE_SHA,
    )
    monkeypatch.setattr(
        rea_handoff_evidence,
        "validate_independent_diff_evidence",
        lambda *args, **kwargs: DIFF_DIGEST,
    )
    candidate, receipt, diff_scan, verification_run, source_run = valid_inputs()
    verification_run["head_branch"] = "rea-candidate/900000099"

    with pytest.raises(HandoffFinalizationError, match="verification_run_identity_rejected"):
        build_review_handoff(
            candidate=candidate,
            candidate_evidence=json.dumps(candidate, sort_keys=True) + "\n",
            receipt=receipt,
            diff_scan=diff_scan,
            verification_run=verification_run,
            source_run=source_run,
            source_run_id=900000000,
            source_run_attempt=1,
            expected_repository="nonkun12/line-bot",
            candidate_parent_sha=BASE_SHA,
        )


def test_build_review_handoff_rejects_source_attempt_substitution(monkeypatch):
    monkeypatch.setattr(
        rea_candidate_dispatch_identity,
        "resolve_candidate_dispatch_base",
        lambda *args, **kwargs: BASE_SHA,
    )
    monkeypatch.setattr(
        rea_handoff_evidence,
        "validate_independent_diff_evidence",
        lambda *args, **kwargs: DIFF_DIGEST,
    )
    candidate, receipt, diff_scan, verification_run, source_run = valid_inputs()
    candidate["orca_lease"]["source_run_attempt"] = 2

    with pytest.raises(HandoffFinalizationError, match="candidate_source_lease_identity_mismatch"):
        build_review_handoff(
            candidate=candidate,
            candidate_evidence=json.dumps(candidate, sort_keys=True) + "\n",
            receipt=receipt,
            diff_scan=diff_scan,
            verification_run=verification_run,
            source_run=source_run,
            source_run_id=900000000,
            source_run_attempt=1,
            expected_repository="nonkun12/line-bot",
            candidate_parent_sha=BASE_SHA,
        )

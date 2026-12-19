import pytest
from datetime import datetime, timezone

from scripts.rea_human_review_receipt import build_rea_human_review_receipt


def evidence():
    candidate = "a" * 40
    return {
        "repository": "nonkun12/line-bot",
        "default_branch": "main",
        "handoff_run": {
            "id": 101, "run_attempt": 1,
            "repository": {"full_name": "nonkun12/line-bot"},
            "path": ".github/workflows/rea-verification-handoff.yml",
            "event": "workflow_run", "status": "completed", "conclusion": "success",
            "head_branch": "main", "head_sha": "9" * 40,
            "updated_at": "2026-12-19T12:00:00Z",
        },
        "handoff": {
            "schema_version": 1, "gate": "REVIEW_REQUIRED",
            "reason_code": "independent_diff_scan_passed_human_review_required",
            "candidate_sha": candidate, "candidate_branch": "rea-candidate/99", "produced_sha": candidate,
            "base_sha": "b" * 40, "task_id": "task-1", "run_nonce": "c" * 32,
            "source_run_id": 99, "source_run_attempt": 1,
            "verification_run_id": 100, "verification_run_attempt": 1,
            "lease_binding": {
                "task_id": "task-1", "base_sha": "b" * 40, "produced_sha": candidate,
                "lease_id": "d" * 64, "lease_owner": "github-actions:worker",
                "lease_run_id": "99", "lease_expires_at": "2026-12-20T00:00:00Z",
            },
            "diff_scan_sha256": "e" * 64,
            "candidate_evidence_sha256": "f" * 64,
            "receipt_sha256": "1" * 64,
            "execution_authorized": False, "patch_authorized": False,
            "hold_clear_authorized": False, "merge_deploy_authorized": False,
        },
        "review_pr": {
            "number": 200, "state": "open", "draft": False, "merged": False,
            "user": {"id": 10, "login": "worker"},
            "base": {"ref": "main", "repo": {"full_name": "nonkun12/line-bot"}},
            "head": {"sha": candidate, "ref": "rea-candidate/99", "repo": {"full_name": "nonkun12/line-bot"}},
        },
        "review": {
            "id": 300, "state": "APPROVED", "commit_id": candidate,
            "user": {"id": 20, "login": "maintainer"},
            "submitted_at": "2026-12-19T12:01:00Z",
        },
        "reviewer_permission": "write",
        "review_history": [{
            "id": 300, "state": "APPROVED", "commit_id": candidate,
            "user": {"id": 20, "login": "maintainer"},
            "submitted_at": "2026-12-19T12:01:00Z",
        }],
        "now": datetime(2026, 12, 19, 12, 2, tzinfo=timezone.utc),
    }


def build(**overrides):
    data = evidence()
    data.update(overrides)
    return build_rea_human_review_receipt(**data)


def test_builds_identity_bound_review_receipt_without_authority():
    receipt = build()
    assert receipt["decision"] == "HUMAN_REVIEW_APPROVED"
    assert receipt["status"] == "REVIEWED"
    assert receipt["task_id"] == "task-1"
    assert receipt["lease_id"] == "d" * 64
    assert receipt["reviewed_commit_sha"] == "a" * 40
    assert receipt["execution_authorized"] is False
    assert receipt["queue_completion_authorized"] is False
    assert len(receipt["receipt_sha256"]) == 64


@pytest.mark.parametrize("mutation", [
    lambda d: d["handoff"].update(gate="PASS"),
    lambda d: d["handoff"].update(execution_authorized=True),
    lambda d: d["handoff"].update(candidate_sha="9" * 40),
    lambda d: d["handoff"].update(candidate_branch="rea-candidate/98"),
    lambda d: d["review_pr"]["head"].update(ref="rea-candidate/98"),
    lambda d: d["review"].update(commit_id="9" * 40),
    lambda d: d["review"].update(state="CHANGES_REQUESTED"),
    lambda d: d["review"].update(submitted_at="2026-12-19T11:00:00Z"),
    lambda d: d["review_pr"].update(draft=True),
    lambda d: d["review_pr"].update(merged=True),
    lambda d: d["review_pr"]["head"].update(sha="9" * 40),
    lambda d: d["review_pr"]["base"].update(ref="release"),
    lambda d: d["review"].update(user={"id": 10, "login": "worker"}),
])
def test_rejects_invalid_or_unbound_review(mutation):
    data = evidence()
    mutation(data)
    with pytest.raises(ValueError):
        build_rea_human_review_receipt(**data)


@pytest.mark.parametrize("permission", ["read", "triage", "none", "", None])
def test_rejects_insufficient_reviewer_permission(permission):
    data = evidence()
    data["reviewer_permission"] = permission
    with pytest.raises(ValueError):
        build_rea_human_review_receipt(**data)


def test_rejects_approval_superseded_by_later_review():
    data = evidence()
    data["review_history"].append({
        "id": 301, "state": "CHANGES_REQUESTED", "commit_id": "a" * 40,
        "user": {"id": 30, "login": "another-reviewer"},
        "submitted_at": "2026-12-19T12:03:00Z",
    })
    with pytest.raises(ValueError, match="approved_review_not_latest_pr_decision"):
        build_rea_human_review_receipt(**data)


def test_rejects_untrusted_handoff_workflow():
    data = evidence()
    data["handoff_run"]["path"] = ".github/workflows/untrusted.yml"
    with pytest.raises(ValueError, match="trusted_handoff_run_identity_invalid"):
        build_rea_human_review_receipt(**data)

from __future__ import annotations

from pathlib import Path

from core.rea_independent_verification import (
    WORKFLOW_PATH,
    evaluate_independent_verification_receipt,
)
from scripts.rea_candidate_dispatch_identity import resolve_candidate_dispatch_base

SHA = "a" * 40
BASE = "b" * 40


def receipt(**overrides):
    value = {
        "schema_version": 1,
        "run_id": 123,
        "verified_sha": SHA,
        "base_sha": BASE,
        "test_outcome": "SUCCESS",
        "identity_outcome": "SUCCESS",
        "risk": "UNKNOWN",
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    value.update(overrides)
    return value


def run(**overrides):
    value = {
        "id": 123,
        "status": "completed",
        "conclusion": "success",
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": WORKFLOW_PATH,
        "event": "pull_request",
        "head_sha": SHA,
        "pull_requests": [{"head": {"sha": SHA}, "base": {"ref": "main", "sha": BASE}}],
    }
    value.update(overrides)
    return value


def test_trusted_sha_bound_receipt_reports_tests_pass_only():
    result = evaluate_independent_verification_receipt(receipt(), run(), expected_sha=SHA)
    assert result["tests"] == "PASS"
    assert result["verified_sha"] == SHA
    assert result["risk"] == "UNKNOWN"
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_current_workflow_schema_v2_receipt_is_accepted_without_granting_authority():
    result = evaluate_independent_verification_receipt(
        receipt(schema_version=2), run(), expected_sha=SHA
    )
    assert result["tests"] == "PASS"
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_pull_request_target_binds_submitted_sha_through_trusted_pr_metadata():
    # pull_request_target executes the trusted base-branch workflow, so the
    # workflow-run head_sha is the base SHA, not the submitted PR head SHA.
    metadata = run(event="pull_request_target", head_sha=BASE)
    result = evaluate_independent_verification_receipt(
        receipt(schema_version=2), metadata, expected_sha=SHA
    )
    assert result["tests"] == "PASS"
    assert result["verified_sha"] == SHA
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False
    assert result["merge_deploy_authorized"] is False


def test_pull_request_target_rejects_mismatched_pr_head_or_base():
    metadata = run(event="pull_request_target", head_sha=BASE)
    metadata["pull_requests"] = [{
        "head": {"sha": "c" * 40},
        "base": {"ref": "main", "sha": BASE},
    }]
    assert evaluate_independent_verification_receipt(
        receipt(schema_version=2), metadata, expected_sha=SHA
    )["tests"] == "UNKNOWN"

    metadata["pull_requests"] = [{
        "head": {"sha": SHA},
        "base": {"ref": "main", "sha": "d" * 40},
    }]
    assert evaluate_independent_verification_receipt(
        receipt(schema_version=2), metadata, expected_sha=SHA
    )["tests"] == "UNKNOWN"


def test_unknown_future_receipt_schema_is_rejected():
    result = evaluate_independent_verification_receipt(
        receipt(schema_version=3), run(), expected_sha=SHA
    )
    assert result["tests"] == "UNKNOWN"
    assert result["reason_code"] == "verification_receipt_schema_mismatch"


def test_receipt_alone_is_never_trusted():
    result = evaluate_independent_verification_receipt(receipt(), None, expected_sha=SHA)
    assert result["tests"] == "UNKNOWN"
    assert result["reason_code"] == "trusted_run_metadata_missing"


def test_run_sha_and_receipt_sha_must_match_expected_sha():
    assert evaluate_independent_verification_receipt(receipt(), run(head_sha="c" * 40), expected_sha=SHA)["tests"] == "UNKNOWN"
    assert evaluate_independent_verification_receipt(receipt(verified_sha="c" * 40), run(), expected_sha=SHA)["tests"] == "UNKNOWN"


def test_wrong_workflow_repository_or_event_is_rejected():
    assert evaluate_independent_verification_receipt(receipt(), run(path="attacker.yml"), expected_sha=SHA)["tests"] == "UNKNOWN"
    assert evaluate_independent_verification_receipt(receipt(), run(repository={"full_name": "attacker/repo"}), expected_sha=SHA)["tests"] == "UNKNOWN"
    assert evaluate_independent_verification_receipt(receipt(), run(event="workflow_dispatch"), expected_sha=SHA)["tests"] == "UNKNOWN"


def test_failed_or_incomplete_runs_do_not_pass():
    assert evaluate_independent_verification_receipt(receipt(), run(conclusion="failure"), expected_sha=SHA)["tests"] == "FAIL"
    assert evaluate_independent_verification_receipt(receipt(), run(status="in_progress", conclusion=None), expected_sha=SHA)["tests"] == "NOT_RUN"


def test_receipt_cannot_grant_authority_or_hide_failed_tests():
    assert evaluate_independent_verification_receipt(receipt(execution_authorized=True), run(), expected_sha=SHA)["tests"] == "UNKNOWN"
    assert evaluate_independent_verification_receipt(receipt(test_outcome="FAILURE"), run(), expected_sha=SHA)["tests"] == "FAIL"


def test_wrong_pull_request_base_is_rejected():
    pr = {"head": {"sha": SHA}, "base": {"ref": "other"}}
    assert evaluate_independent_verification_receipt(receipt(), run(pull_requests=[pr]), expected_sha=SHA)["tests"] == "UNKNOWN"


def test_line_dev_and_candidate_push_runs_are_accepted_only_for_exact_sha():
    push = run(event="push", head_branch="line-dev/123", pull_requests=[])
    assert evaluate_independent_verification_receipt(receipt(), push, expected_sha=SHA)["tests"] == "PASS"
    push["head_branch"] = "rea-candidate/123"
    assert evaluate_independent_verification_receipt(receipt(), push, expected_sha=SHA)["tests"] == "PASS"
    push["head_branch"] = "main"
    assert evaluate_independent_verification_receipt(receipt(), push, expected_sha=SHA)["tests"] == "UNKNOWN"


def test_workflow_dispatch_is_accepted_only_on_isolated_branches_and_exact_sha():
    manual = run(event="workflow_dispatch", head_branch="line-dev/123", pull_requests=[])
    assert evaluate_independent_verification_receipt(receipt(), manual, expected_sha=SHA)["tests"] == "PASS"
    manual["head_branch"] = "rea-candidate/123"
    assert evaluate_independent_verification_receipt(receipt(), manual, expected_sha=SHA)["tests"] == "PASS"
    manual["head_branch"] = "main"
    assert evaluate_independent_verification_receipt(receipt(), manual, expected_sha=SHA)["tests"] == "UNKNOWN"
    manual["head_branch"] = "feature/untrusted"
    assert evaluate_independent_verification_receipt(receipt(), manual, expected_sha=SHA)["tests"] == "UNKNOWN"


def test_receipt_run_id_and_pr_base_sha_are_bound_to_trusted_run():
    assert evaluate_independent_verification_receipt(
        receipt(run_id=999), run(), expected_sha=SHA
    )["tests"] == "UNKNOWN"
    assert evaluate_independent_verification_receipt(
        receipt(base_sha="c" * 40), run(), expected_sha=SHA
    )["tests"] == "UNKNOWN"



def candidate_source_run(**overrides):
    value = {
        "id": 456,
        "status": "in_progress",
        "conclusion": None,
        "repository": {"full_name": "nonkun12/line-bot"},
        "path": ".github/workflows/distributed-autonomous-loop.yml",
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": BASE,
    }
    value.update(overrides)
    return value


def test_candidate_dispatch_binds_numeric_branch_to_active_loop_run_and_parent_sha():
    assert resolve_candidate_dispatch_base(
        candidate_source_run(),
        repository="nonkun12/line-bot",
        branch="rea-candidate/456",
        candidate_sha=SHA,
        parent_sha=BASE,
    ) == BASE


def test_candidate_dispatch_accepts_completed_successful_source_run():
    metadata = candidate_source_run(status="completed", conclusion="success")
    assert resolve_candidate_dispatch_base(
        metadata,
        repository="nonkun12/line-bot",
        branch="rea-candidate/456",
        candidate_sha=SHA,
        parent_sha=BASE,
    ) == BASE


def test_candidate_dispatch_rejects_wrong_source_run_identity_or_workflow():
    cases = [
        candidate_source_run(id=457),
        candidate_source_run(repository={"full_name": "attacker/repo"}),
        candidate_source_run(path="attacker.yml"),
        candidate_source_run(head_branch="feature/untrusted"),
        candidate_source_run(event="push"),
        candidate_source_run(status="queued"),
        candidate_source_run(status="completed", conclusion="failure"),
    ]
    for metadata in cases:
        try:
            resolve_candidate_dispatch_base(
                metadata,
                repository="nonkun12/line-bot",
                branch="rea-candidate/456",
                candidate_sha=SHA,
                parent_sha=BASE,
            )
        except ValueError:
            continue
        raise AssertionError("untrusted source run metadata was accepted")


def test_candidate_dispatch_rejects_branch_and_sha_mismatches():
    cases = [
        ("rea-candidate/0456", SHA, BASE),
        ("rea-candidate/not-a-run", SHA, BASE),
        ("rea-candidate/456", "not-a-sha", BASE),
        ("rea-candidate/456", SHA, "c" * 40),
    ]
    for branch, candidate_sha, parent_sha in cases:
        try:
            resolve_candidate_dispatch_base(
                candidate_source_run(),
                repository="nonkun12/line-bot",
                branch=branch,
                candidate_sha=candidate_sha,
                parent_sha=parent_sha,
            )
        except ValueError:
            continue
        raise AssertionError("mismatched candidate identity was accepted")


def test_candidate_workflow_dispatch_uses_verified_parent_without_unbound_base_sha():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "rea-independent-verification.yml"
    ).read_text(encoding="utf-8")
    dispatch = workflow.split(
        'elif [ "$EVENT_NAME" = "workflow_dispatch" ]; then', 1
    )[1].split('elif [ "$EVENT_NAME" = "workflow_run"', 1)[0]
    candidate_start = dispatch.index('if [[ "$HEAD_BRANCH" =~ ^rea-candidate/')
    candidate_end = dispatch.index('elif [[ "$PR_NUMBER"', candidate_start)
    candidate = dispatch[candidate_start:candidate_end]
    pr_dispatch = workflow.split(
        'if [ "$EVENT_NAME" = "pull_request"', 1
    )[1].split('elif [ "$EVENT_NAME" = "workflow_dispatch"', 1)[0]

    assert 'base_sha="$(git merge-base "$base_sha" "$actual")"' not in candidate
    assert 'parent_sha="$(git rev-parse "$actual^")"' in candidate
    assert 'scripts.rea_candidate_dispatch_identity' in candidate
    assert 'base_sha="$(git merge-base "$base_sha" "$actual")"' in pr_dispatch

from core.merge_approval_ai import evaluate_merge_approval_candidate, normalize_github_reviews

SHA = "a" * 40


def pr(**overrides):
    value = {
        "number": 42, "head_sha": SHA, "state": "open",
        "base_ref": "main", "draft": False, "mergeable": True,
        "author": "contributor",
    }
    value.update(overrides)
    return value


def checks(**overrides):
    value = {
        name: {"status": "success", "head_sha": SHA}
        for name in ("pytest", "ai_code_review", "rea_independent_verification")
    }
    value.update(overrides)
    return value


def reviews(**overrides):
    return [
        {"reviewer": "reviewer-a", "reviewer_id": 101, "decision": "APPROVE", "head_sha": SHA, "independent": True},
        {"reviewer": "reviewer-b", "reviewer_id": 102, "decision": "APPROVE", "head_sha": SHA, "independent": True},
    ]


def rea(**overrides):
    value = {
        "status": "PASS", "verified_sha": SHA, "independent": True,
        "merge_deploy_authorized": False,
    }
    value.update(overrides)
    return value


def evaluate(**overrides):
    args = {
        "pull_request": pr(), "checks": checks(),
        "reviewer_decisions": reviews(), "rea_evidence": rea(),
        "stop_state": "INACTIVE", "hold_state": "CLEAR",
    }
    args.update(overrides)
    return evaluate_merge_approval_candidate(**args)


def test_all_gates_pass_only_produces_non_authorizing_candidate():
    result = evaluate()
    assert result["status"] == "APPROVAL_CANDIDATE"
    assert result["head_sha"] == SHA
    assert result["requires_human_signed_approval"] is True
    assert result["merge_authorized"] is False
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["hold_clear_authorized"] is False


def test_rejects_invalid_or_missing_pr_identity():
    assert evaluate(pull_request=None)["reason_code"] == "pull_request_metadata_missing"
    assert evaluate(pull_request=pr(head_sha="bad"))["reason_code"] == "pull_request_head_sha_invalid"


def test_rejects_closed_draft_wrong_base_or_unmergeable_pr():
    for changes, reason in [
        ({"state": "closed"}, "pull_request_not_open"),
        ({"draft": True}, "pull_request_is_draft_or_unknown"),
        ({"base_ref": "release"}, "pull_request_base_not_main"),
        ({"mergeable": False}, "pull_request_not_confirmed_mergeable"),
    ]:
        assert evaluate(pull_request=pr(**changes))["reason_code"] == reason


def test_stop_or_hold_blocks_candidate():
    assert evaluate(stop_state="ACTIVE")["reason_code"] == "stop_state_not_inactive"
    assert evaluate(hold_state="HOLD")["reason_code"] == "global_hold_not_clear"


def test_every_required_check_must_succeed_on_exact_head_sha():
    assert evaluate(checks=None)["reason_code"] == "required_checks_missing"
    bad = checks()
    bad["pytest"] = {"status": "success", "head_sha": "b" * 40}
    assert evaluate(checks=bad)["reason_code"] == "check_not_success_for_head:pytest"
    bad = checks()
    bad["rea_independent_verification"] = {"status": "failure", "head_sha": SHA}
    assert evaluate(checks=bad)["reason_code"] == "check_not_success_for_head:rea_independent_verification"


def test_requires_two_distinct_independent_reviewers_not_author():
    assert evaluate(reviewer_decisions=reviews()[:1])["reason_code"] == "independent_reviews_insufficient"
    duplicate = reviews()
    duplicate[1]["reviewer"] = "reviewer-a"
    duplicate[1]["reviewer_id"] = 101
    assert evaluate(reviewer_decisions=duplicate)["reason_code"] == "review_decision_not_independent_sha_bound"
    author = reviews()
    author[0]["reviewer"] = "contributor"
    assert evaluate(reviewer_decisions=author)["reason_code"] == "review_decision_not_independent_sha_bound"


def test_reviewer_identity_comparison_is_case_insensitive():
    author_case_variant = reviews()
    author_case_variant[0]["reviewer"] = "Contributor"
    assert evaluate(reviewer_decisions=author_case_variant)["reason_code"] == "review_decision_not_independent_sha_bound"

    duplicate_case_variant = reviews()
    duplicate_case_variant[1]["reviewer"] = "REVIEWER-A"
    duplicate_case_variant[1]["reviewer_id"] = 101
    assert evaluate(reviewer_decisions=duplicate_case_variant)["reason_code"] == "review_decision_not_independent_sha_bound"


def test_rejects_review_for_different_sha_or_non_approval():
    wrong = reviews()
    wrong[0]["head_sha"] = "c" * 40
    assert evaluate(reviewer_decisions=wrong)["reason_code"] == "review_decision_not_independent_sha_bound"
    reject = reviews()
    reject[1]["decision"] = "COMMENT"
    assert evaluate(reviewer_decisions=reject)["reason_code"] == "review_decision_not_independent_sha_bound"


def test_rea_must_be_independent_and_bound_to_exact_head_without_authority():
    assert evaluate(rea_evidence=None)["reason_code"] == "rea_evidence_missing"
    assert evaluate(rea_evidence=rea(verified_sha="d" * 40))["reason_code"] == "rea_evidence_not_pass_for_exact_head"
    assert evaluate(rea_evidence=rea(merge_deploy_authorized=True))["reason_code"] == "rea_evidence_not_pass_for_exact_head"



def test_normalizes_actual_github_review_payloads_and_rejects_stale_or_pending():
    metadata = pr()
    raw = [
        {
            "user": {"login": "Reviewer-A", "id": 101},
            "state": "APPROVED", "commit_id": SHA,
            "submitted_at": "2026-12-14T07:00:00Z",
        },
        {
            "user": {"login": "reviewer-b", "id": 102},
            "state": "APPROVED", "commit_id": SHA,
            "submitted_at": "2026-12-14T07:01:00Z",
        },
        {
            "user": {"login": "reviewer-c", "id": 103},
            "state": "APPROVED", "commit_id": "b" * 40,
            "submitted_at": "2026-12-14T07:02:00Z",
        },
        {
            "user": {"login": "reviewer-d", "id": 104},
            "state": "APPROVED", "commit_id": SHA,
            "submitted_at": None,
        },
    ]
    normalized = normalize_github_reviews(metadata, raw)
    assert len(normalized) == 4
    assert normalized[0]["decision"] == "APPROVE"
    assert normalized[0]["reviewer_id"] == 101
    assert normalized[2]["head_sha"] != SHA
    assert normalized[3]["independent"] is False


def test_github_review_normalizer_rejects_invalid_input():
    assert normalize_github_reviews(None, []) == []
    assert normalize_github_reviews(pr(head_sha="invalid"), []) == []
    assert normalize_github_reviews(pr(), None) == []

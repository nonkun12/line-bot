import pytest

from scripts.rea_workflow_run_pr_resolver import select_pr_number


SHA = "a" * 40
REPO = "nonkun12/line-bot"


def pr(number=1986, *, sha=SHA, base_ref="main", head_repo=REPO,
       base_repo=REPO, state="open", merged_at=None):
    return {
        "number": number,
        "state": state,
        "merged_at": merged_at,
        "head": {"sha": sha, "repo": {"full_name": head_repo}},
        "base": {"ref": base_ref, "repo": {"full_name": base_repo}},
    }


def test_resolves_exact_open_same_repository_main_pr():
    assert select_pr_number([pr()], expected_sha=SHA, repository=REPO) == 1986


def test_resolves_merged_pr_using_merged_at():
    assert select_pr_number(
        [pr(state="closed", merged_at="2026-12-09T00:00:00Z")],
        expected_sha=SHA,
        repository=REPO,
    ) == 1986


@pytest.mark.parametrize(
    "candidate",
    [
        pr(head_repo="fork-owner/line-bot"),
        pr(base_repo="fork-owner/line-bot"),
        pr(base_ref="release"),
        pr(sha="b" * 40),
        pr(state="closed"),
        {"number": 1986, "head": {}, "base": {}},
        None,
    ],
)
def test_rejects_untrusted_or_nonmatching_pr(candidate):
    assert select_pr_number([candidate], expected_sha=SHA, repository=REPO) is None


def test_rejects_zero_or_multiple_matches():
    assert select_pr_number([], expected_sha=SHA, repository=REPO) is None
    assert select_pr_number([pr(), pr(number=1987)], expected_sha=SHA, repository=REPO) is None


def test_rejects_invalid_sha_repository_and_boolean_pr_number():
    assert select_pr_number([pr()], expected_sha="not-a-sha", repository=REPO) is None
    assert select_pr_number([pr()], expected_sha=SHA, repository="other") is None
    assert select_pr_number(
        [pr(number=True)], expected_sha=SHA, repository=REPO
    ) is None

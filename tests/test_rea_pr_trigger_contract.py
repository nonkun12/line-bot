from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "rea-independent-verification.yml"


def test_rea_independent_verification_runs_on_pr_head_and_binds_exact_sha():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "pull_request:" in source
    assert "branches: [main]" in source
    assert "types: [opened, synchronize, reopened]" in source
    assert 'if [ "$EVENT_NAME" = "pull_request" ]' in source
    assert 'gh api "repos/$GITHUB_REPOSITORY/pulls/$PR_NUMBER"' in source
    assert 'if [ "$pr_head_sha" != "$EXPECTED_SHA" ]; then' in source
    assert 'git fetch --no-tags origin "refs/pull/$PR_NUMBER/head"' in source
    assert "test \"$actual\" = \"$EXPECTED_SHA\"" in source

from pathlib import Path


WORKFLOW = Path(".github/workflows/opencode.yml")


def test_opencode_github_trigger_is_owner_only_and_comment_explicit():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "issue_comment:" in source
    assert "github.event.comment.user.login == github.repository_owner" in source
    # Accept only the exact command or command followed by an argument separator.
    assert "github.event.comment.body == '/opencode'" in source
    assert "startsWith(github.event.comment.body, '/opencode ')" in source
    assert "github.event.comment.body == '/oc'" in source
    assert "startsWith(github.event.comment.body, '/oc ')" in source


def test_opencode_uses_only_local_lfm3_and_no_paid_provider_secrets():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "ollama/lfm3:1.7b-qad-q4_0" in source
    assert "ollama pull lfm3:1.7b-qad-q4_0" in source
    assert '"model": "ollama/lfm3:1.7b-qad-q4_0"' in source
    assert "@opencode/cli@2.5.1" in source
    assert 'npm install --global --prefix "$RUNNER_TEMP/opencode-npm"' in source
    assert 'echo "$RUNNER_TEMP/opencode-npm/bin" >> "$GITHUB_PATH"' in source
    assert "npm install --global @opencode/cli@2.5.1" not in source
    assert 'env -u GH_TOKEN -u GITHUB_TOKEN opencode run --standalone --agent smoke-test' in source
    assert '"tools": {}' in source
    assert '"action": "*", "resource": "*", "effect": "deny"' in source
    assert 'timeout 180s' in source
    assert 'OPENCODE_LFM3_OK' in source
    assert 'Do not use tools' in source
    assert "anomalyco/opencode/github@latest" not in source
    assert "ANTHROPIC_API_KEY" not in source
    assert "OPENAI_API_KEY" not in source
    assert "GEMINI_API_KEY" not in source


def test_opencode_requires_free_only_guard_and_standard_runner():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "FREE_ONLY_BILLING_GUARD_CONFIRMED" in source
    assert "evaluate_actions_billing_guard" in source
    assert "runs-on: ubuntu-24.04" in source
    assert "contents: read" in source
    assert "pull-requests: read" in source
    assert "issues: write" in source
    assert "contents: write" not in source
    assert '"action": "*", "resource": "*", "effect": "deny"' in source
    assert '"action": "read", "resource": "*", "effect": "allow"' in source
    assert '"action": "external_directory", "resource": "*", "effect": "deny"' in source
    assert '"action": "read", "resource": "*.env", "effect": "deny"' in source
    assert '"action": "read", "resource": "*.env.*", "effect": "deny"' in source
    assert "gh pr diff \"$ISSUE_NUMBER\"" in source
    assert "PR diff (untrusted)" in source
    assert "Do not edit files" in source
    assert r'"\\n\\nPR diff (untrusted):\\n"' not in source


def test_opencode_rejects_fork_draft_and_non_main_pull_requests():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "OPENCODE_BLOCKED=fork_pr" in source
    assert "OPENCODE_BLOCKED=closed_or_draft_pr" in source
    assert "OPENCODE_BLOCKED=base_repository" in source


def test_opencode_workflow_does_not_enable_deploy_or_auto_merge():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "AUTO_DEPLOY" not in source
    assert "AUTO_APPLY_PATCH" not in source
    assert "enable_auto_merge" not in source
    assert "merge_pull_request" not in source

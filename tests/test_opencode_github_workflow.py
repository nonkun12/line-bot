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
    assert "timeout 180s" in source
    assert "OPENCODE_LFM3_OK" in source
    assert "Do not use tools" in source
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
    autofix = source.split("  autofix:", 1)[1]
    assert "contents: write" in autofix
    assert "pull-requests: write" in autofix
    assert '"action": "*", "resource": "*", "effect": "deny"' in source
    assert '"tools": {}' in source
    assert '"mode": "primary"' in source
    assert "timeout 180s" in source
    assert "OPENCODE_LFM3_OK" in source
    assert "gh issue comment" in source
    assert "--body-file" in source


def test_opencode_rejects_fork_draft_and_non_main_pull_requests():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "OPENCODE_BLOCKED=fork_pr" in source
    assert "OPENCODE_BLOCKED=closed_or_draft_pr" in source
    assert "OPENCODE_BLOCKED=non_main_base" in source


def test_autofix_requires_explicit_repository_opt_in():
    source = WORKFLOW.read_text(encoding="utf-8")
    autofix = source.split("  autofix:", 1)[1]
    assert "vars.OPENCODE_AUTOFIX_ENABLED == 'true'" in autofix


def test_autofix_still_never_merges_or_deploys():
    source = WORKFLOW.read_text(encoding="utf-8")
    autofix = source.split("  autofix:", 1)[1]
    assert "gh pr merge" not in autofix
    assert "AUTO_DEPLOY" not in autofix
    assert "AUTO_APPLY_PATCH" not in autofix


def test_owner_fix_command_runs_editing_agent_without_github_credentials():
    source = WORKFLOW.read_text(encoding="utf-8")
    autofix = source.split("  autofix:", 1)[1]
    assert "startsWith(github.event.comment.body, '/opencode fix ')" in autofix
    assert "startsWith(github.event.comment.body, '/oc fix ')" in autofix
    assert '"github-fix"' in autofix
    assert '"action": "edit"' in autofix
    assert 'env -i HOME="$HOME" PATH="$PATH" OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NUM_PARALLEL=1 opencode run --standalone --agent github-fix' in autofix
    assert "env -u GH_TOKEN -u GITHUB_TOKEN opencode run --standalone --agent github-fix" not in autofix
    assert "OLLAMA_HOST=127.0.0.1:11434" in autofix
    assert "ollama pull lfm3:1.7b-qad-q4_0" in autofix


def test_autofix_requires_exact_owner_declared_file_scope():
    source = WORKFLOW.read_text(encoding="utf-8")
    autofix = source.split("  autofix:", 1)[1]
    assert "explicit_files_required" in autofix
    assert "--files=" in autofix
    assert "REQUESTED_FILES" in autofix
    assert '"action": "edit", "resource": path, "effect": "allow"' in autofix
    assert "changed_path_outside_owner_scope" in autofix
    assert "git add --pathspec-from-file=/tmp/opencode-requested-paths.txt" in autofix
    assert "python -m pytest -q" in autofix
    assert "gh pr create --draft --base main" in autofix
    assert "git push --set-upstream origin" in autofix
    assert '"resource": "core/**"' not in autofix
    assert '"resource": "scripts/**"' not in autofix

def test_autofix_never_merges_or_deploys():
    source = WORKFLOW.read_text(encoding="utf-8")
    autofix = source.split("  autofix:", 1)[1]
    assert "gh pr merge" not in autofix
    assert "gh workflow run" not in autofix
    assert "AUTO_DEPLOY" not in autofix
    assert "AUTO_APPLY_PATCH" not in autofix

def test_fix_command_does_not_also_run_smoke_job():
    source = WORKFLOW.read_text(encoding="utf-8")
    smoke = source.split("  autofix:", 1)[0]
    assert "!startsWith(github.event.comment.body, '/opencode fix ')" in smoke
    assert "!startsWith(github.event.comment.body, '/oc fix ')" in smoke


def test_autofix_denies_protected_paths_and_isolates_model_environment():
    source = WORKFLOW.read_text(encoding="utf-8")
    autofix = source.split("  autofix:", 1)[1]
    for token in (
        '"approval", "auth", "billing", "dispatch", "execution"',
        '"safety", "policy", "gate", "gateway", "deploy"',
        '"workflow", "opencode", "secret"',
    ):
        assert token in autofix
    assert 'env -i HOME="$HOME" PATH="$PATH"' in autofix
    assert "env -u GH_TOKEN -u GITHUB_TOKEN" not in autofix
    assert '"action": "shell"' not in autofix
    assert '"action": "external_directory", "resource": "*", "effect": "deny"' in autofix
    assert '"action": "grep", "resource": "*", "effect": "allow"' not in autofix
    assert '"action": "read", "resource": "*.env", "effect": "deny"' in autofix
    assert '"action": "read", "resource": "*.env.*", "effect": "deny"' in autofix
    assert '"action": "read", "resource": "secrets/**", "effect": "deny"' in autofix
    assert "python -m pytest -q" in autofix
    assert "changed_path_outside_owner_scope" in autofix



def test_github_tokens_are_step_scoped_not_exposed_to_install_or_model_steps():
    source = WORKFLOW.read_text(encoding="utf-8")
    for job_name in ("  opencode:", "  autofix:"):
        job = source.split(job_name, 1)[1]
        job_env = job.split("    steps:", 1)[0]
        assert "GH_TOKEN:" not in job_env
        assert "GITHUB_TOKEN:" not in job_env

    autofix = source.split("  autofix:", 1)[1]
    assert autofix.count("GH_TOKEN: ${{ github.token }}") == 2
    assert autofix.count("GITHUB_TOKEN: ${{ github.token }}") == 1
    assert "IS_PULL_REQUEST:" in autofix
    assert "Reject unsafe PR context" not in autofix
    assert "OPENCODE_BLOCKED=non_main_base" in autofix
    assert "OPENCODE_BLOCKED=fork_pr" in autofix
    for step_name in (
        "Install and start loopback-only Ollama",
        "Install pinned OpenCode CLI",
        "Require explicit repair file scope and prepare isolated agent",
        "Run OpenCode without GitHub credentials",
        "Enforce exact changed-path boundary and run tests",
    ):
        step = autofix.split(f"      - name: {step_name}", 1)[1].split("      - name:", 1)[0]
        assert "GH_TOKEN:" not in step
        assert "GITHUB_TOKEN:" not in step
    assert "env -i HOME=\"$HOME\" PATH=\"$PATH\"" in autofix
    assert "      - name: Enforce free-only standard-runner billing guard and reject unsafe PR context\n        env:\n          GH_TOKEN: ${{ github.token }}" in autofix
    assert "      - name: Publish verified fix as a draft PR\n        env:\n          GH_TOKEN: ${{ github.token }}\n          GITHUB_TOKEN: ${{ github.token }}" in source

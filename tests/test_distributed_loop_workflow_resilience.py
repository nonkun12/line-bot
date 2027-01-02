"""Contract tests for Distributed Loop preflight resilience."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_issue_discovery_retries_and_validates_paginated_api_responses():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Load all existing issues for candidate deduplication")
    end = text.index("- name: Publish read-only task review backlog digest", start)
    step = text[start:end]
    assert 'while [ "$attempt" -le 3 ]' in step
    assert 'gh api --paginate "$endpoint"' in step
    assert "GH_TOKEN: ${{ github.token }}" in step
    assert "jq -es" in step
    assert 'sleep "$((attempt * 2))"' in step
    assert "GitHub pagination blocked after" in step
    assert r"\${" not in step


def test_work_finder_failure_artifact_preserves_sanitized_reason_for_repair():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("if python -m scripts.work_finder_ai")
    end = text.index("- name: Policy-admit one verified test-only task", start)
    step = text[start:end]
    assert "error_message = re.sub" in step
    assert '"error_message": error_message' in step
    assert "/tmp/work-finder-stderr.txt" in step
    assert "stderr_sha256" in step


def test_candidate_pool_distinguishes_skipped_task_from_missing_task_evidence():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Build review-only self-improvement candidate pool")
    end = text.index("- name: Upload review-only self-improvement candidates", start)
    step = text[start:end]
    assert "RUN_TASK_CONCLUSION" in step
    assert '!= "skipped"' in step
    assert "missing after an attempted task" in step
    assert "loading the existing durable state branch read-only" in step


def test_goal_runtime_bridge_sets_pythonpath_for_scripts_package_imports():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "PYTHONPATH=. python scripts/goal_runtime_bridge.py" in text
    assert "python scripts/goal_runtime_bridge.py" not in text.replace(
        "PYTHONPATH=. python scripts/goal_runtime_bridge.py", ""
    )


def test_exact_task_comment_dispatch_is_bounded_and_preserves_task_identity():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "startsWith(github.event.comment.body, '/distributed-loop task_id=')" in text
    assert "from core.distributed_loop_contract import parse_command" in text
    assert 'SELECTED_TASK_ID="$command_task_id"' in text
    assert 'refill_args+=(--task-id "$SELECTED_TASK_ID")' in text

def test_task_limit_comment_parser_uses_canonical_role_contract():
    text = WORKFLOW.read_text(encoding="utf-8")
    validate = text.split("- name: Validate requested task limit", 1)[1].split("- name: Validate optional request correlation ID", 1)[0]
    assert "parse_issue_comment" in validate
    assert "COMMENT_AUTHOR_ASSOCIATION" in validate
    assert "catalog_admission|execution_approval|resume" in validate

def test_queue_progress_runs_once_with_real_inputs_without_help_preflight():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "scripts/distributed_loop_queue_progress.py --help" not in text
    assert 'scripts/distributed_loop_queue_progress.py --queue "$progress_queue" --state /tmp/autonomous-loop-state.json --results /tmp/minimal-autonomous-loop.jsonl' in text
    assert '--queue "$progress_queue"' in text
    assert '--state /tmp/autonomous-loop-state.json' in text
    assert '--results /tmp/minimal-autonomous-loop.jsonl' in text
    assert 'QUEUE_PROGRESS_BLOCKED: cli_script_missing' in text
    assert 'QUEUE_PROGRESS_BLOCKED: queue_unreadable' in text



def test_catalog_execution_opt_in_is_explicit_and_defaults_disabled():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "AUTONOMOUS_LOOP_EXECUTION_ENABLED: ${{ vars.AUTONOMOUS_LOOP_EXECUTION_ENABLED || 'false' }}" in text


def test_rea_pr_verification_uses_trusted_base_workflow_and_scanner():
    rea = ROOT / ".github" / "workflows" / "rea-independent-verification.yml"
    text = rea.read_text(encoding="utf-8")
    assert "workflow_run:" in text
    assert "pull_request_target:" not in text
    assert "permissions:\n  actions: read\n  contents: read\n  pull-requests: read" in text
    assert 'workflows: ["Pytest"]' in text
    assert "github.event.workflow_run.conclusion == 'success'" in text
    assert 'repos/$GITHUB_REPOSITORY/commits/$EXPECTED_SHA/pulls' in text
    assert 'github.event.workflow_run.head_sha' in text
    assert "github.repository_id" in text
    assert "pull_requests[0].head.repo.full_name" not in text
    assert "pull_requests[0].base.repo.full_name" not in text
    assert "python -m scripts.rea_workflow_run_pr_resolver" in text
    resolver = (ROOT / "scripts" / "rea_workflow_run_pr_resolver.py").read_text(encoding="utf-8")
    assert "merged_at" in resolver and "select_pr_number" in resolver
    assert "github.event_name" in text and "github.event.workflow_run.event" in text
    assert "github.event.workflow_run.head_repository.id" in text
    assert "  tests:" in text and "  rea:" in text
    assert "needs: [tests]" in text
    assert "needs.tests.result == 'success'" in text
    assert "ref: ${{ github.event.repository.default_branch }}" in text
    assert 'git fetch --no-tags origin "refs/pull/$PR_NUMBER/head"' in text
    assert "from scripts.rea_readonly_scanner import scan_commit_diff" in text
    assert "execution_authorized\": False" in text
    assert "merge_deploy_authorized\": False" in text


def test_rea_pr_scan_is_read_only_and_does_not_execute_pr_code():
    rea = ROOT / ".github" / "workflows" / "rea-independent-verification.yml"
    text = rea.read_text(encoding="utf-8")
    trusted_job = text.split("  rea:\n", 1)[1]
    assert "persist-credentials: true" in trusted_job
    assert "python -m pytest" not in trusted_job
    assert "AUTO_APPLY_PATCH" not in trusted_job or "'false'" in trusted_job
    assert "scan_commit_diff(" in trusted_job
    assert "workflow_run:" in text
    assert "pull_request_target:" not in text
    assert "github.event_name == 'workflow_run'" in text
    assert "Validate completed upstream Pytest" in text


def test_distributed_loop_blocks_execution_when_sandbox_is_not_provisioned():
    text = WORKFLOW.read_text(encoding="utf-8")
    sandbox_start = text.index("- name: Provision and verify network-isolated test sandbox")
    sandbox_end = text.index("- name: Policy-admit one verified test-only task", sandbox_start)
    sandbox = text[sandbox_start:sandbox_end]
    assert "id: sandbox" in sandbox
    assert 'echo "ready=true" >> "$GITHUB_OUTPUT"' in sandbox
    assert 'echo "ready=false" >> "$GITHUB_OUTPUT"' in sandbox
    # Consume the explicit step output in both downstream steps; do not rely on
    # a cross-step GITHUB_ENV value for the security-critical readiness gate.
    assert text.count("AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY: ${{ steps.sandbox.outputs.ready || 'false' }}") == 2
    admission_start = text.index("- name: Policy-admit one verified test-only task")
    admission_end = text.index("- name: Create bounded review-only task issues", admission_start)
    admission = text[admission_start:admission_end]
    assert 'AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY:-false' in admission
    assert 'reason=sandbox_not_provisioned' in admission
    assert 'queue["tasks"] = []' in admission
    assert '"execution_queue_cleared": had_tasks' in admission

    runner_start = text.index("- name: Run one bounded autonomous task")
    runner_end = text.index("- name: Diagnose held tasks with REA", runner_start)
    runner = text[runner_start:runner_end]
    assert "Defense in depth" in runner
    assert 'AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY:-false' in runner
    assert 'queue["tasks"] = []' in runner
    assert runner.index("effective task queue cleared") < runner.index("PYTHONPATH=. python scripts/goal_runtime_bridge.py")

    final_start = text.index("- name: Build final distributed loop report")
    final = text[final_start:]
    assert 'policy.get("reason") == "sandbox_not_provisioned"' in final
    assert 'outcome, reason = "BLOCKED", "sandbox_not_provisioned"' in final
    assert "サンドボックス未準備のため実行キューを空にし" in final


def test_rea_verifies_successful_main_push_after_merge_without_pr_lookup():
    rea = ROOT / ".github" / "workflows" / "rea-independent-verification.yml"
    text = rea.read_text(encoding="utf-8")
    assert "github.event.workflow_run.event == 'push'" in text
    assert "github.event.workflow_run.head_branch == 'main'" in text
    assert 'elif [ "$UPSTREAM_EVENT" = "push" ]; then' in text
    assert 'elif [ "$EVENT_NAME" = "workflow_run" ] && [ "$UPSTREAM_EVENT" = "push" ]; then' in text
    assert 'base_sha="$(git rev-parse "$actual^")"' in text
    assert "Post-merge REA requires a trusted main-branch push SHA." in text


def test_owner_issue_comment_can_start_bounded_discovery_without_widening_pr_commands():
    source = WORKFLOW.read_text(encoding="utf-8")
    job_if = source.split("  minimal-loop:", 1)[1].split("    # Pin a known LTS image", 1)[0]
    issue_gate = job_if.split("github.event_name == 'issue_comment' &&", 2)[-1]
    assert "!github.event.issue.pull_request" in issue_gate
    assert "github.event.comment.author_association == 'OWNER'" in issue_gate
    for command in (
        "/distributed-loop",
        "/distributed-loop max_tasks=1",
        "/distributed-loop max_tasks=2",
        "/distributed-loop max_tasks=3",
        "/distributed-loop max_tasks=4",
    ):
        assert f"github.event.comment.body == '{command}'" in issue_gate
    # Issue comments may dispatch only the exact owner-approved Goal Runtime
    # execution command; Orca task selection and resume remain PR-only.
    issue_branch = issue_gate.split("!github.event.issue.pull_request", 1)[1].split(") ||", 1)[0]
    assert "startsWith(github.event.comment.body, '/distributed-loop execute_task_id=')" in issue_branch
    assert "github.event.comment.body == '/distributed-loop task_id='" not in issue_branch
    assert "resume_task_id=" not in issue_branch
    assert "github.event.issue.pull_request &&" in job_if
    assert "TASK_DISCOVERY_ENABLED:" in source
    assert "WORK_FINDER_ENABLED:" in source
    assert "(!github.event.issue.pull_request && github.event.comment.author_association == 'OWNER')" in source
    assert "AUTONOMOUS_LOOP_EXECUTION_ENABLED: ${{ vars.AUTONOMOUS_LOOP_EXECUTION_ENABLED || 'false' }}" in source
    assert "AUTO_APPLY_PATCH: 'false'" in source
    assert "AUTO_DEPLOY: 'false'" in source

def test_distributed_loop_posts_final_report_to_issue_or_pull_request_by_event_type():
    text = WORKFLOW.read_text(encoding="utf-8")
    final_start = text.index("- name: Build final distributed loop report")
    final_end = text.index("- name: Wake Render before LINE final report", final_start)
    final = text[final_start:final_end]
    assert '${GITHUB_EVENT_NAME}" = "issue_comment"' in final
    assert 'gh issue comment "$PR_NUMBER"' in final
    assert 'gh pr comment "$PR_NUMBER"' in final
    assert 'IS_PULL_REQUEST_COMMENT' in final

def test_opencode_admission_failure_reason_is_archived_without_widening_execution():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Admit exact owner-approved task or consult local Gemma 4 E2B")
    end = text.index("- name: Run one bounded autonomous task", start)
    step = text[start:end]
    assert "tee /tmp/opencode-task-admission.log" in step
    assert "admission_rc=${PIPESTATUS[0]}" in step
    assert 'exit "$admission_rc"' in step
    assert "Local Gemma 4 E2B admission failed closed" in step
    artifact = text[text.index("- name: Archive bounded policy and execution evidence"):]
    assert "/tmp/opencode-task-admission.log" in artifact
    assert "/tmp/opencode-task-admission.json" in artifact
    # GitHub Actions applies the implicit success() condition to ordinary
    # sequential steps. The runner must not override it with always()/failure().
    runner = text[end:text.index("- name: Record pre-execution OpenCode admission block", end)]
    assert "- name: Run one bounded autonomous task" in runner
    assert "id: run_task" in runner
    assert "if: always()" not in runner
    assert "if: failure()" not in runner


def test_distributed_loop_uses_pinned_opencode_cli_version():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "@opencode/cli@2.5.1" in text
    assert "@opencode/cli@latest" not in text

def test_orca_preexecution_safety_blocks_are_recorded_without_fake_task_failures():
    text = WORKFLOW.read_text(encoding="utf-8")
    runner_start = text.index("- name: Run one bounded autonomous task")
    runner_end = text.index("- name: Diagnose held tasks with REA", runner_start)
    runner = text[runner_start:runner_end]
    assert "pre_execution_block()" in runner
    assert not any(line.strip().startswith("GH_TOKEN:") for line in runner.splitlines())
    assert "touch /tmp/autonomous-loop-not-run /tmp/autonomous-loop-pre-execution-blocked" in runner
    assert 'pre_execution_block "global_hold_or_emergency_stop_active_or_unverified"' in runner
    assert 'pre_execution_block "free_only_billing_guard_blocked"' in runner
    assert "\n              exit 80" not in runner
    assert "\n                exit 80" not in runner
    rag_start = text.index("- name: Export sanitized Recovery RAG history")
    rag_end = text.index("- name: Verify policy-admitted test change", rag_start)
    assert "autonomous-loop-not-run" in text[rag_start:rag_end]
    hold_start = text.index("- name: Persist failed task Recovery AI HOLD only")
    hold_end = text.index("- name: Advisory Creator-Critic review", hold_start)
    hold = text[hold_start:hold_end]
    assert "steps.run_task.conclusion == 'failure'" in hold
    assert "Failed-task result evidence is missing" in hold
    final_start = text.index("- name: Build final distributed loop report")
    final_end = text.index("- name: Wake Render before LINE final report", final_start)
    final = text[final_start:final_end]
    assert "autonomous-loop-pre-execution-blocked" in final
    assert 'result="BLOCKED"' in final
    assert 'result_reason="$(cat /tmp/autonomous-loop-blocked-reason)"' in final

def test_task_bound_approval_heredoc_uses_column_zero_shell_delimiter():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("# Verify owner approvals, but pass only IDs present in this run's")
    end = text.index("if ! python -m scripts.autonomous_test_task_admission", start)
    approval = text[start:end]

    # YAML removes the ten-space block indentation. The heredoc payload and
    # terminator must therefore use exactly that indentation in the source,
    # leaving both at column zero in the shell script passed to bash.
    for line in (
        "2208|review-coverage-gap-281166951c|tests/test_recovery_ai.py|utc_now",
        "2207|review-coverage-gap-c9ae6f4a3e|tests/test_obsidian_mac_bridge.py|main",
        "2206|review-coverage-gap-90e348f039|tests/test_macos_kanban_obsidian_readiness.py|main",
        "2078|review-coverage-gap-b355e388aa|tests/test_english_core_image_auto_batch.py|main",
        "APPROVALS",
    ):
        assert "\n          " + line + "\n" in approval
        assert "\n            " + line + "\n" not in approval

    assert "done <<'APPROVALS'" in approval
    assert "--approved-candidate-id" in approval
    assert "$candidate_id" in approval



def test_post_rea_global_hold_recheck_retries_read_and_remains_fail_closed():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Recheck emergency STOP and Global HOLD before reconciliation")
    end = text.index("- name: Reconcile legacy finalized task after independent REA verification", start)
    step = text[start:end]
    assert "read_ok=false" in step
    assert "for attempt in 1 2 3" in step
    assert 'if gh api "repos/$REPOSITORY/issues/$GLOBAL_HOLD_CONTROL_ISSUE" > "$issue_file"; then' in step
    assert 'sleep "$((attempt * 2))"' in step
    assert 'if [ "$read_ok" != "true" ]; then' in step
    assert "Global HOLD state could not be re-read after independent verification" in step
    assert "exit 1" in step
    assert "scripts.rea_finalization_guard" in step


def test_distributed_loop_skips_all_render_network_steps():
    text = WORKFLOW.read_text(encoding="utf-8")
    wake = text.split("- name: Wake Render before LINE final report", 1)[1].split("- name: Publish cloud Orca runtime snapshot to Render", 1)[0]
    publish = text.split("- name: Publish cloud Orca runtime snapshot to Render", 1)[1].split("- name: Notify LINE of distributed loop final report", 1)[0]
    assert "github.event_name == 'workflow_dispatch' && github.event.inputs.enable_render_network == 'true'" in wake
    assert "github.event_name == 'workflow_dispatch' && github.event.inputs.enable_render_network == 'true'" in publish
    notify = text.split("- name: Notify LINE of distributed loop final report", 1)[1].split("- name: Upload durable run evidence", 1)[0]
    assert "github.event_name == 'workflow_dispatch'" in notify
    assert "github.event.inputs.enable_render_network == 'true'" in notify
    assert "env.AUTONOMOUS_TEST_ADMISSION_POLICY != 'true'" in notify
    assert "line-bot-yvea.onrender.com/internal/push" in notify


def test_owner_reviewed_resume_identity_reaches_goal_bridge_after_refill():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Prepare bounded runtime task refill")
    end = text.index("- name: Verify optional signed iPhone advisory", start)
    step = text[start:end]
    refill = step.index("python -m scripts.autonomous_task_refill")
    forward = step.index('echo "GOAL_RESUME_TASK_ID=$RESUME_TASK_ID" >> "$GITHUB_ENV"')
    assert 'if [ "$command_kind" = "resume" ]; then' in step
    assert 'RESUME_TASK_ID="$command_task_id"' in step
    assert 'ISSUE_COMMENT_AUTHOR_ASSOCIATION:' in step
    assert forward > refill
    assert 'if [ -n "$RESUME_TASK_ID" ]; then' in step
    bridge = (ROOT / "scripts" / "goal_runtime_bridge.py").read_text(encoding="utf-8")
    assert 'os.environ.get("GOAL_RESUME_TASK_ID", "").strip()' in bridge



def test_diagnostic_only_mode_isolated_from_task_and_render_execution():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "diagnostic_only:" in text
    assert "default: false" in text.split("diagnostic_only:", 1)[1].split("request_id:", 1)[0]
    minimal = text.split("  minimal-loop:", 1)[1].split("    # Pin a known LTS image", 1)[0]
    assert "github.event.inputs.diagnostic_only != 'true'" in minimal
    diagnostic = text.split("  diagnostic-only:", 1)[1]
    assert "if: github.event_name == 'issue_comment' && github.event.comment.author_association == 'OWNER'" in diagnostic
    assert "permissions:\n      contents: read" in diagnostic
    assert "scripts.autonomous_task_refill" in diagnostic
    assert "render-client-service-readiness-deadline-timeout-20261231" in diagnostic
    assert "upload-artifact@v4" in diagnostic
    for forbidden in (
        "Run one bounded autonomous task",
        "goal_runtime_bridge.py",
        "orca_multi_lease",
        "onrender.com",
        "/internal/push",
        "curl ",
        "secrets.",
        "AUTO_DEPLOY: 'true'",
    ):
        assert forbidden not in diagnostic
    assert "diagnostic-only" in diagnostic
    assert "github.event.comment.body ==" in diagnostic


def test_owner_issue_comment_routes_only_to_diagnostic_job():
    text = WORKFLOW.read_text(encoding="utf-8")
    command = "/distributed-loop diagnostic_only task_id=render-client-service-readiness-deadline-timeout-20261231"
    minimal = text.split("  minimal-loop:", 1)[1].split("    # Pin a known LTS image", 1)[0]
    diagnostic = text.split("  diagnostic-only:", 1)[1]
    assert "github.event_name == 'issue_comment'" in diagnostic
    assert "github.event.comment.author_association == 'OWNER'" in diagnostic
    assert "github.event.comment.body == '" + command + "'" in diagnostic
    assert ") &&\n      !(" in minimal
    assert command in minimal
    assert "github.event.comment.author_association == 'OWNER'" in minimal
    assert "Run one bounded autonomous task" not in diagnostic
    assert "goal_runtime_bridge.py" not in diagnostic
    assert "onrender.com" not in diagnostic


def test_goal_runtime_uses_run_local_policy_catalog_for_execution_preapproval():
    text = WORKFLOW.read_text(encoding="utf-8")
    step = text.split("- name: Admit exact owner-approved task or consult local Gemma 4 E2B", 1)[1].split("- name: Resolve exact single-task dispatch identity", 1)[0]
    assert "APPROVAL_QUEUE_PATH: ${{ env.AUTONOMOUS_LOOP_TASK_QUEUE || '/tmp/autonomous-loop-policy-runtime-queue.json' }}" in step
    assert "APPROVAL_CATALOG_PATH: /tmp/autonomous-loop-policy-runtime-catalog.json" in step
    assert "APPROVAL_CATALOG_PATH: ${{ env.AUTONOMOUS_LOOP_TASK_CATALOG || '.github/autonomous-loop-task-catalog.json' }}" not in step

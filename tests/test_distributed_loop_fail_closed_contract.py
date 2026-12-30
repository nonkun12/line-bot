from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_invalid_queue_progress_fails_source_workflow():
    workflow = (ROOT / ".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    marker = 'if [ "${QUEUE_PROGRESS_INVALID:-false}" = "true" ]; then'
    assert marker in workflow
    block = workflow.split(marker, 1)[1].split("\n          fi", 1)[0]
    assert "exit 1" in block


def test_postrun_flags_blocked_source_report_even_when_conclusion_is_success():
    workflow = (ROOT / ".github/workflows/distributed-loop-postrun.yml").read_text(encoding="utf-8")
    assert 'source_blocked = "- 結果: **BLOCKED**" in original_report' in workflow
    assert 'catalog_blocked = source_blocked and result_reason.startswith((' in workflow
    assert '"catalog_exhausted_held:"' in workflow
    assert '"catalog_exhausted_review_pending:"' in workflow
    assert '"catalog_exhausted_mixed:"' in workflow
    assert "Source workflow final report is BLOCKED" in workflow


def test_publish_gate_uses_the_same_runtime_queue_as_task_execution():
    workflow = (ROOT / ".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    assert 'queue_path = Path(os.environ.get("AUTONOMOUS_LOOP_TASK_QUEUE", ".github/autonomous-loop-tasks.json"))' in workflow


def test_queue_progress_failure_reports_only_safe_diagnostic_class():
    workflow = (ROOT / ".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    assert 'progress_output_file=/tmp/distributed-loop-queue-progress.out' in workflow
    assert '>"$progress_output_file" 2>"$progress_error_file"' in workflow
    assert "grep -hE '^QUEUE_PROGRESS_BLOCKED: [A-Za-z][A-Za-z0-9_]*$'" in workflow
    assert 'Queue progress evidence invalid (${progress_diagnostic})' in workflow
    assert 'echo "- Task runner step (Actions status): ${LOOP_OUTCOME:-not_run}"' in workflow
    assert 'echo "- 実タスク結果: $result"' in workflow


def test_held_catalog_exhaustion_is_blocked_not_misreported_as_queue_empty():
    workflow = (ROOT / ".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    assert "tee /tmp/autonomous-loop-refill-report.json" in workflow
    assert 'eligible == 0 and isinstance(held, list) and held' in workflow
    assert 'catalog_exhausted_held:' in workflow
    assert 'catalog_exhausted_review_pending:' in workflow
    assert "reason = held_reason" in workflow
    assert "action = 'review_held_tasks'" in workflow


def test_held_task_resume_is_removed_from_normal_loop_and_is_review_only():
    workflow = (ROOT / ".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    review = (ROOT / ".github/workflows/register-resume-review.yml").read_text(encoding="utf-8")
    assert "- name: Resume one explicitly approved held task" not in workflow
    assert "scripts.confirm_recovery_resume_review" not in workflow
    assert "scripts.resume_held_task" in review
    assert "--queue /tmp/runtime-task-resume-evidence/autonomous-loop-policy-runtime-queue.json" in review
    assert "scripts/verify_runtime_task_resume_identity.py" in review
    assert "failure_run_id" in review
    assert "--cause-fixed" in review
    assert "resume_requires_review" in review


def test_every_blocked_final_outcome_fails_source_workflow():
    workflow = (ROOT / ".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    marker = 'if [ "$result" = "BLOCKED" ]; then'
    assert marker in workflow
    block = workflow.split(marker, 1)[1].split("\n          fi", 1)[0]
    assert 'echo "::error::Distributed Loop blocked:' in block
    assert "exit 1" in block
    assert '&& [ "$result_reason" = "discovery_failed" ]' not in workflow


def test_policy_admission_uses_explicit_sandbox_probe_output():
    workflow = (ROOT / ".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    sandbox = workflow.split("- name: Provision and verify network-isolated test sandbox", 1)[1].split(
        "- name: Policy-admit one verified test-only task", 1
    )[0]
    policy = workflow.split("- name: Policy-admit one verified test-only task", 1)[1].split(
        "- name:", 1
    )[0]
    assert "id: sandbox" in sandbox
    assert 'echo "ready=true" >> "$GITHUB_OUTPUT"' in sandbox
    assert 'echo "ready=false" >> "$GITHUB_OUTPUT"' in sandbox
    assert 'echo "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY=true" >> "$GITHUB_ENV"' in sandbox
    assert 'echo "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY=false" >> "$GITHUB_ENV"' in sandbox
    assert 'if [ "${AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY:-false}" != "true" ]; then' in policy
    fail_closed = policy.split('if [ "${AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY:-false}" != "true" ]; then', 1)[1]
    assert 'queue["tasks"] = []' in fail_closed
    assert 'reason=sandbox_not_provisioned' in fail_closed

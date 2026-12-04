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
    assert 'grep -hE' in workflow
    assert '"$progress_output_file" "$progress_error_file"' in workflow
    assert "grep -hE '^QUEUE_PROGRESS_BLOCKED: [A-Za-z][A-Za-z0-9_]*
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
    assert "--queue .github/autonomous-loop-task-catalog.json" in review
    assert "--cause-fixed" in review
    assert "resume_requires_review" in review
" in workflow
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
    assert "--queue .github/autonomous-loop-task-catalog.json" in review
    assert "--cause-fixed" in review
    assert "resume_requires_review" in review

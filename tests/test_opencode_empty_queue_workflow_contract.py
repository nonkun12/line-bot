from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_empty_runtime_queue_skips_opencode_and_is_not_an_approval():
    source = WORKFLOW.read_text(encoding="utf-8")
    start = source.index("- name: Admit exact owner-approved task or consult local Gemma 4 E2B")
    end = source.index("- name: Run one bounded autonomous task", start)
    step = source[start:end]

    empty_guard = step.index('if [ "$task_count" -eq 0 ]; then')
    opencode_call = step.index("python -m scripts.opencode_task_admission")
    assert empty_guard < opencode_call
    assert '"status":"NO_TASK"' in step
    assert '"execution_approved":false' in step
    assert "OPENCODE_TASK_ADMISSION=NO_TASK reason=approved_queue_empty" in step
    assert "Local Gemma 4 E2B was not invoked; no task was approved or executed." in step


def test_invalid_runtime_queue_schema_remains_fail_closed():
    source = WORKFLOW.read_text(encoding="utf-8")
    start = source.index("- name: Admit exact owner-approved task or consult local Gemma 4 E2B")
    end = source.index("- name: Run one bounded autonomous task", start)
    step = source[start:end]

    invalid_guard = step.index('if [ "$task_count" -lt 0 ]; then')
    empty_guard = step.index('if [ "$task_count" -eq 0 ]; then')
    opencode_call = step.index("python -m scripts.opencode_task_admission")
    assert invalid_guard < empty_guard < opencode_call
    assert "Runtime task queue schema is invalid; refusing admission." in step

from pathlib import Path


def test_workflow_validator_accepts_exact_task_execution_approval_comment():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    runtime = Path("scripts/run_guarded_runtime.py").read_text(encoding="utf-8")

    approval_pattern = (
        r"execute_task_id=([a-z0-9][a-z0-9._-]{2,99})"
        r"[[:space:]]confirm_execution=true[[:space:]]reviewed=true"
    )
    assert approval_pattern in workflow
    assert "startsWith(github.event.comment.body, '/distributed-loop execute_task_id=')" in workflow
    assert "execute_task_id=([a-z0-9][a-z0-9._-]{2,99}) confirm_execution=true" in runtime


def test_execution_approval_comment_remains_single_task_bounded():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    assert 'expected="1"' in workflow
    assert "MAX_TASKS" in workflow
    assert "AUTO_APPLY_PATCH: 'false'" in workflow
    assert "AUTO_DEPLOY: 'false'" in workflow

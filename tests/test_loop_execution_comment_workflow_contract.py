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


def test_normal_execution_approval_does_not_select_orca_worker_route():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    resolve = workflow.split("name: Resolve exact single-task dispatch identity", 1)[1].split(
        "name: Run one bounded autonomous task", 1
    )[0]
    # Only the explicit Orca command may populate ORCA_EXPECTED_TASK_ID.
    assert 'r"/orca-task task_id=([a-z0-9][a-z0-9._-]{2,99})"' in resolve
    assert 'r"/distributed-loop task_id=' not in resolve
    assert 'r"/distributed-loop execute_task_id=' not in resolve
    assert "ORCA_EXPECTED_TASK_ID={orca_task_id}" in resolve
    assert "DISPATCH_TASK_ID" in resolve


def test_owner_can_dispatch_exact_goal_task_from_issue_comment():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    job_gate = workflow.split("  minimal-loop:\n    if:", 1)[1].split("    # Pin", 1)[0]
    assert "!github.event.issue.pull_request" in job_gate
    assert "startsWith(github.event.comment.body, '/distributed-loop execute_task_id=')" in job_gate
    assert "github.event.comment.author_association == 'OWNER'" in job_gate

from pathlib import Path


def test_workflow_validator_accepts_exact_task_execution_approval_comment():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    runtime = Path("scripts/run_guarded_runtime.py").read_text(encoding="utf-8")

    from core.distributed_loop_contract import parse_command, parse_issue_comment

    # Command grammar is asserted against the canonical contract parser rather
    # than a duplicated regex literal in the Workflow adapter.
    valid = "/distributed-loop execute_task_id=agent-events-empty-payload-immutable-20261230-r2 confirm_execution=true reviewed=true"
    assert parse_command(valid) == {
        "kind": "execution_approval",
        "task_id": "agent-events-empty-payload-immutable-20261230-r2",
        "max_tasks": 1,
    }
    assert parse_issue_comment(valid, "OWNER") == parse_command(valid)
    assert parse_issue_comment(valid, "MEMBER") is None
    assert parse_command(valid + " extra") is None
    assert "startsWith(github.event.comment.body, '/distributed-loop execute_task_id=')" in workflow
    assert "parse_issue_comment" in workflow
    assert "parse_command" in runtime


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


def test_exact_admission_uses_canonical_contract_and_registered_task_allowlist():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    runtime = Path("scripts/run_guarded_runtime.py").read_text(encoding="utf-8")
    exact_gate = workflow.split('EXACT_TASK_ID=""', 1)[1].split(
        'if [ "${AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY', 1
    )[0]

    from core.distributed_loop_contract import parse_issue_comment, task_target

    admission = "/distributed-loop task_id=obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    execution = "/distributed-loop execute_task_id=agent-events-empty-payload-immutable-20261230-r2 confirm_execution=true reviewed=true"
    assert parse_issue_comment(admission, "OWNER")["kind"] == "catalog_admission"
    assert parse_issue_comment(admission, "MEMBER")["kind"] == "catalog_admission"
    assert parse_issue_comment(admission, "COLLABORATOR")["kind"] == "catalog_admission"
    assert parse_issue_comment(execution, "OWNER")["kind"] == "execution_approval"
    assert parse_issue_comment(execution, "MEMBER") is None
    assert task_target("obsidian-search-notes-invalid-utf8-boundary-20261230-r2") == "tests/test_obsidian.py"
    assert task_target("unregistered-task-id") is None

    # The Workflow delegates grammar, role checks, and registered-task membership.
    assert "parse_issue_comment" in exact_gate
    assert "task_target" in exact_gate
    assert "obsidian-search-notes-invalid-utf8-boundary-20261230-r2" not in exact_gate
    assert "agent-events-empty-payload-immutable-20261230-r1" not in exact_gate
    assert "agent-events-empty-payload-immutable-20261230-r2" not in exact_gate
    # Independent sandbox, execution, and global runtime checks remain in place.
    assert 'if [ "${AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY' in workflow
    assert "parse_command" in runtime

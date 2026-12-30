import json
from pathlib import Path


def test_workflow_validator_accepts_exact_task_execution_approval_comment():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    runtime = Path("scripts/run_guarded_runtime.py").read_text(encoding="utf-8")
    contract = json.loads(Path("core/distributed_loop_contract.json").read_text(encoding="utf-8"))
    assert contract["commands"]["execution_approval"]["prefix"] == "/distributed-loop execute_task_id="
    assert contract["commands"]["execution_approval"]["suffix"] == " confirm_execution=true reviewed=true"
    assert "parse_issue_comment" in workflow
    assert "parse_issue_comment" in runtime
    assert "execute_task_id=([a-z0-9][a-z0-9._-]{2,99})" not in workflow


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
    assert "parse_issue_comment" in resolve
    assert "matches_task_id" in resolve
    assert 'r"/orca-task task_id=' not in resolve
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


def test_exact_admission_requires_execute_confirmation_and_owner():
    workflow = Path(".github/workflows/distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    runtime = Path("scripts/run_guarded_runtime.py").read_text(encoding="utf-8")
    exact_gate = workflow.split("# The shared contract validates exact command syntax", 1)[1].split(
        'if [ "${AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY', 1
    )[0]

    # Workflow delegates exact syntax, role, task ID, and task target to one contract.
    contract = json.loads(Path("core/distributed_loop_contract.json").read_text(encoding="utf-8"))
    assert set(contract["commands"]) == {"catalog_admission", "execution_approval", "resume", "orca_task_claim"}
    assert contract["commands"]["catalog_admission"]["roles"] == ["OWNER", "MEMBER", "COLLABORATOR"]
    assert contract["commands"]["execution_approval"]["roles"] == ["OWNER"]
    assert contract["commands"]["execution_approval"]["max_tasks"] == 1
    assert "parse_issue_comment" in exact_gate
    assert "task_target(selected_id)" in exact_gate
    assert "load_contract().get(\"task_sources\", {})" in exact_gate
    assert "agent-events-empty-payload-immutable-20261230-r2" not in exact_gate

    # Runtime delegates the exact command grammar to the same contract.
    assert "parse_issue_comment" in runtime
    assert 'r"/distributed-loop execute_task_id=' not in runtime
    assert 'r"/distributed-loop task_id=' not in runtime

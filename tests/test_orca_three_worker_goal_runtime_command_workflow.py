from pathlib import Path


def test_three_worker_goal_runtime_owner_command_keeps_human_approval_gate():
    workflow = Path(".github/workflows/orca-three-worker-goal-runtime.yml").read_text(
        encoding="utf-8"
    )

    assert "issue_comment:" in workflow
    assert "types: [created]" in workflow
    assert "github.event.comment.body == '/orca-three-worker-goal-runtime'" in workflow
    assert "github.event.comment.author_association == 'OWNER'" in workflow
    assert "github.event.comment.user.login == 'nonkun12'" in workflow
    assert "environment: orca-admission" in workflow
    assert "Human approval is required in the protected `orca-admission` environment." in workflow
    assert "Recovery AI retry/execution authorization: **false**" in workflow
    assert "Patch application / merge / deploy: **disabled**" in workflow


def test_three_worker_goal_runtime_issue_comment_cannot_start_from_non_owner():
    workflow = Path(".github/workflows/orca-three-worker-goal-runtime.yml").read_text(
        encoding="utf-8"
    )

    assert "github.event.comment.author_association == 'OWNER'" in workflow
    assert "github.event.comment.user.login == 'nonkun12'" in workflow
    assert "github.event.comment.body == '/orca-three-worker-goal-runtime'" in workflow

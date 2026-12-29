"""Regression tests for bounded issue-comment discovery bootstrap."""
from pathlib import Path

WORKFLOW = (Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml")


def test_allowlisted_issue_comments_enable_review_discovery_and_work_finder():
    source = WORKFLOW.read_text(encoding="utf-8")
    allowlist = (
        "github.event.comment.body == '/distributed-loop'",
        "github.event.comment.body == '/distributed-loop max_tasks=1'",
        "github.event.comment.body == '/distributed-loop max_tasks=2'",
        "github.event.comment.body == '/distributed-loop max_tasks=3'",
        "github.event.comment.body == '/distributed-loop max_tasks=4'",
    )
    discovery = source.split("      TASK_DISCOVERY_ENABLED:", 1)[1].split("      WORK_FINDER_ENABLED:", 1)[0]
    finder = source.split("      WORK_FINDER_ENABLED:", 1)[1].split("      INCIDENT_CATEGORY:", 1)[0]
    for command in allowlist:
        assert command in discovery and command in finder
    for block in (discovery, finder):
        assert "github.event.issue.pull_request" in block
        for role in ("OWNER", "MEMBER", "COLLABORATOR"):
            assert f"github.event.comment.author_association == '{role}'" in block


def test_other_issue_comment_commands_do_not_enable_discovery():
    source = WORKFLOW.read_text(encoding="utf-8")
    discovery = source.split("      TASK_DISCOVERY_ENABLED:", 1)[1].split("      WORK_FINDER_ENABLED:", 1)[0]
    finder = source.split("      WORK_FINDER_ENABLED:", 1)[1].split("      INCIDENT_CATEGORY:", 1)[0]
    for block in (discovery, finder):
        for command in ("task_id=", "execute_task_id=", "resume_task_id="):
            assert command not in block


def test_discovery_does_not_grant_execution_or_bypass_sandbox():
    source = WORKFLOW.read_text(encoding="utf-8")
    assert "AUTO_APPLY_PATCH: 'false'" in source
    assert "AUTO_DEPLOY: 'false'" in source
    assert "AUTONOMOUS_LOOP_EXECUTION_ENABLED: ${{ vars.AUTONOMOUS_LOOP_EXECUTION_ENABLED || 'false' }}" in source
    sandbox = source.split("      - name: Provision and verify network-isolated test sandbox", 1)[1].split("      - name:", 1)[0]
    assert "if: success() && env.TRIGGER_MODE == 'normal'" in sandbox
    assert "env.TASK_DISCOVERY_ENABLED == 'true'" not in sandbox
    assert "env.WORK_FINDER_ENABLED == 'true'" not in sandbox
    assert "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY=true" in sandbox

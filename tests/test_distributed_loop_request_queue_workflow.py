from __future__ import annotations

from pathlib import Path


def test_distributed_loop_serializes_runs_without_unsupported_queue_key():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")

    concurrency = workflow.split("concurrency:", 1)[1].split("\njobs:", 1)[0]
    assert "group: recovery-ai-ledger-and-orca-admission" in concurrency
    assert "cancel-in-progress: false" in concurrency
    assert "queue:" not in concurrency


def test_line_request_correlation_id_is_optional_and_validated():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")

    assert "request_id:" in workflow
    assert "request_id=${{ inputs.request_id || 'scheduled' }}" in workflow
    assert "github.event.inputs.request_id" in workflow
    assert "([0-9a-f]{32}|[0-9]{1,20})" in workflow


def test_queue_does_not_change_safety_limits_or_auto_deploy():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")

    assert "AUTO_APPLY_PATCH: 'false'" in workflow
    assert "AUTO_DEPLOY: 'false'" in workflow
    assert "HERMES_ADVISOR_ENABLED: 'false'" in workflow
    assert "SELF_IMPROVEMENT_CREATOR_CRITIC: 'false'" in workflow

def test_actionlint_config_does_not_ignore_unsupported_concurrency_queue():
    config = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "actionlint.yaml"
    ).read_text(encoding="utf-8")

    assert '".github/workflows/distributed-autonomous-loop.yml":' in config
    assert 'unexpected key "queue" for "concurrency" section' in config
    assert "ignore:" in config



def test_resume_review_registration_requires_explicit_cause_fixed_confirmation():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "register-resume-review.yml"
    ).read_text(encoding="utf-8")

    assert "request_resume_review" in workflow
    assert "confirm_cause_fixed=true" in workflow
    assert "inputs.confirm_cause_fixed == true" in workflow
    assert "github.event.comment.author_association == 'OWNER'" in workflow
    assert "github.event.comment.author_association == 'MEMBER'" in workflow
    assert "github.event.comment.author_association == 'COLLABORATOR'" in workflow


def test_resume_review_registration_never_executes_the_held_task():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github"
        / "workflows"
        / "register-resume-review.yml"
    ).read_text(encoding="utf-8")

    assert "scripts.resume_held_task" in workflow
    assert "scripts.confirm_recovery_resume_review" not in workflow
    assert "autonomous_task_refill" not in workflow
    assert "Run one bounded autonomous task" not in workflow
    assert "DURABLE_REVIEW_PENDING" in workflow

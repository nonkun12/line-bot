"""Contract tests for Distributed Loop preflight resilience."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_issue_discovery_retries_and_validates_paginated_api_responses():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Load all existing issues for candidate deduplication")
    end = text.index("- name: Publish read-only task review backlog digest", start)
    step = text[start:end]
    assert 'while [ "$attempt" -le 3 ]' in step
    assert 'gh api --paginate "$endpoint"' in step
    assert "jq -es" in step
    assert 'sleep "$((attempt * 2))"' in step
    assert "task discovery is blocked" in step
    assert r"\${" not in step


def test_candidate_pool_distinguishes_skipped_task_from_missing_task_evidence():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index("- name: Build review-only self-improvement candidate pool")
    end = text.index("- name: Upload review-only self-improvement candidates", start)
    step = text[start:end]
    assert "RUN_TASK_CONCLUSION" in step
    assert '!= "skipped"' in step
    assert "missing after an attempted task" in step
    assert "loading the existing durable state branch read-only" in step


def test_goal_runtime_bridge_sets_pythonpath_for_scripts_package_imports():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "PYTHONPATH=. python scripts/goal_runtime_bridge.py" in text
    assert "python scripts/goal_runtime_bridge.py" not in text.replace(
        "PYTHONPATH=. python scripts/goal_runtime_bridge.py", ""
    )


def test_exact_task_comment_dispatch_is_bounded_and_preserves_task_identity():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "startsWith(github.event.comment.body, '/distributed-loop task_id=')" in text
    assert r"^/distributed-loop[[:space:]]task_id=([a-z0-9][a-z0-9._-]{2,99})$" in text
    assert 'SELECTED_TASK_ID="${BASH_REMATCH[1]}"' in text
    assert 'refill_args+=(--task-id "$SELECTED_TASK_ID")' in text

def test_queue_progress_preflight_diagnostic_uses_real_newline_for_grep():
    text = WORKFLOW.read_text(encoding="utf-8")
    start = text.index('if [ -n "$progress_preflight_diagnostic" ]; then')
    end = text.index("progress_exit=2", start)
    step = text[start:end]
    assert "printf '%s\\n'" in step
    assert "printf '%s\\\\n'" not in step



def test_catalog_execution_opt_in_is_explicit_and_defaults_disabled():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "AUTONOMOUS_LOOP_EXECUTION_ENABLED: ${{ vars.AUTONOMOUS_LOOP_EXECUTION_ENABLED || 'false' }}" in text

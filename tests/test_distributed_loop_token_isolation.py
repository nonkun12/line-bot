"""Static regression checks for distributed-loop credential isolation."""
from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_task_runtime_does_not_receive_github_token():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("      - name: Run one bounded autonomous task\n")
    end = workflow.index("\n      - name:", start + 1)
    task_step = workflow[start:end]
    assert "GITHUB_TOKEN: ${{ github.token }}" in task_step
    assert "goal_runtime_bridge removes both token variables" in task_step
    assert not any(line.strip().startswith("GH_TOKEN:") for line in task_step.splitlines())
    assert "git remote set-url origin" not in task_step
    assert "x-access-token:" not in task_step


def test_publish_keeps_token_scoped_to_publish_step():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("      - name: Publish verified development branch\n")
    end = workflow.index("      - name: Persist completed task state\n", start)
    publish_step = workflow[start:end]
    assert "GH_TOKEN: ${{ github.token }}" in publish_step
    assert "auth_url=" in publish_step



def test_isolated_candidate_publisher_never_embeds_token_in_git_remote_url():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("      - name: Publish isolated REA candidate for independent verification\n")
    end = workflow.index("      - name: Archive isolated candidate evidence\n", start)
    candidate_step = workflow[start:end]
    assert "https://x-access-token:" not in candidate_step
    assert "auth_url" not in candidate_step
    assert "GIT_CONFIG_VALUE_0" in candidate_step
    assert "base64.b64encode" in candidate_step
    assert "GITHUB_TOKEN: ${{ github.token }}" in candidate_step


def test_task_subprocess_strips_orchestration_github_credentials():
    bridge = (Path(__file__).resolve().parents[1] / "scripts" / "goal_runtime_bridge.py").read_text(encoding="utf-8")
    assert 'env.pop("GITHUB_TOKEN", None)' in bridge
    assert 'env.pop("GH_TOKEN", None)' in bridge

def test_three_worker_hold_persistence_token_is_scoped_to_dedicated_step():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("      - name: Persist three-worker Recovery AI HOLDs\n")
    end = workflow.index("\n      - name:", start + 1)
    persistence_step = workflow[start:end]
    assert "GH_TOKEN: ${{ github.token }}" in persistence_step
    assert "GIT_CONFIG_VALUE_0" in persistence_step
    assert "git -C /tmp/orca-three-worker-durable-state push origin" in persistence_step
    task_start = workflow.index("      - name: Run one bounded autonomous task\n")
    task_end = workflow.index("\n      - name:", task_start + 1)
    task_step = workflow[task_start:task_end]
    assert "GH_TOKEN:" not in task_step
    assert "x-access-token:" not in task_step



def test_task_process_receives_no_orchestration_github_credentials():
    bridge = (Path(__file__).resolve().parents[1] / "scripts" / "goal_runtime_bridge.py").read_text(encoding="utf-8")
    assert 'env.pop("GITHUB_TOKEN", None)' in bridge
    assert 'env.pop("GH_TOKEN", None)' in bridge


def test_durable_state_push_rebases_and_retries_without_force_push():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    start = workflow.index("          push_worktree() {")
    end = workflow.index("\n          }", start) + len("\n          }")
    push = workflow[start:end]
    assert 'while [ "$attempt" -le 3 ]' in push
    assert 'git -C /tmp/orca-three-worker-durable-state rebase "origin/$state_branch"' in push
    assert 'git -C /tmp/orca-three-worker-durable-state push origin "HEAD:refs/heads/$state_branch"' in push
    assert "--force" not in push
    assert "Recovery state push retries exhausted" in push

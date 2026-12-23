from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_policy_admission_uses_verified_local_gemma4_e2b_without_paid_router_key():
    text = WORKFLOW.read_text(encoding="utf-8")
    inference = text.index('- name: Install and verify Gemma 4 E2B on hosted CPU')
    admission = text.index('- name: Policy-admit one verified test-only task')
    proof = text.index('LOCAL_MODEL_INFERENCE_VERIFIED=true', inference, admission)
    gate = text.index('LOCAL_MODEL_INFERENCE_VERIFIED:-false', admission)
    assert inference < proof < admission < gate
    assert 'LOCAL_MODEL_PROVIDER=litert-local' in text[inference:admission]
    assert 'LOCAL_MODEL_PROVIDER:-' in text[admission:]
    assert 'reason=local_model_inference_unverified' in text[admission:]
    assert 'OPENROUTER_API_KEY' not in text[admission:text.index('- name: Run one bounded autonomous task', admission)]


def test_local_gemma4_e2b_policy_admission_remains_fail_closed():
    text = WORKFLOW.read_text(encoding="utf-8")
    admission = text.index('- name: Policy-admit one verified test-only task')
    runner = text.index('- name: Run one bounded autonomous task', admission)
    block = text[admission:runner]
    assert 'AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY:-false' in block
    assert 'sandbox_not_provisioned' in block
    assert 'emergency_stop_active_or_unverifiable' in block
    assert 'persistent_catalog_modified":false' in block
    assert 'durable_state_modified":false' in block
    assert 'held_tasks_resumed":false' in block


def test_distributed_loop_task_client_receives_verified_gemma4_e2b_timeout():
    text = WORKFLOW.read_text(encoding="utf-8")
    task = text.index('- name: Run one bounded autonomous task')
    next_step = text.find('\n      - name:', task + 1)
    block = text[task:] if next_step < 0 else text[task:next_step]
    assert 'RSI_LOCAL_MODEL_TIMEOUT: "240"' in block


def test_issue_comment_loop_trigger_enables_only_bounded_trusted_discovery():
    text = WORKFLOW.read_text(encoding="utf-8")
    discovery = next(line for line in text.splitlines() if line.strip().startswith("TASK_DISCOVERY_ENABLED:"))
    finder = next(line for line in text.splitlines() if line.strip().startswith("WORK_FINDER_ENABLED:"))
    for line in (discovery, finder):
        assert "github.event_name == 'issue_comment'" in line
        assert "github.event.issue.pull_request" in line
        assert "github.event.comment.author_association == 'OWNER'" in line
        assert "github.event.comment.author_association == 'MEMBER'" in line
        assert "github.event.comment.author_association == 'COLLABORATOR'" in line
        assert "github.event.comment.body == '/distributed-loop max_tasks=1'" in line
        assert "github.event.comment.body == '/distributed-loop max_tasks=4'" in line
        assert "github.event.comment.body == '/distributed-loop task_id='" not in line
    assert "inputs.enable_task_discovery" in discovery
    assert "inputs.enable_task_discovery" in finder


def test_task_api_chat_preflight_runs_before_local_model_proof():
    text = WORKFLOW.read_text(encoding="utf-8")
    inference = text.index("- name: Install and verify Gemma 4 E2B on hosted CPU")
    api_check = text.index("python -m scripts.local_model_smoke_test", inference)
    proof = text.index("LOCAL_MODEL_INFERENCE_VERIFIED=true", inference)
    admission = text.index("- name: Policy-admit one verified test-only task", inference)
    assert inference < api_check < proof < admission
    assert "RSI_LOCAL_MODEL_PROTOCOL=litert-local" in text[inference:proof]
    assert "RSI_LOCAL_MODEL_NAME=gemma4-e2b-32k" in text[inference:proof]

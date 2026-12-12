from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml"


def test_policy_admission_uses_verified_local_lfm3_without_paid_router_key():
    text = WORKFLOW.read_text(encoding="utf-8")
    inference = text.index('- name: Start and verify local LFM3 inference')
    admission = text.index('- name: Policy-admit one verified test-only task')
    proof = text.index('LOCAL_MODEL_INFERENCE_VERIFIED=true', inference, admission)
    gate = text.index('LOCAL_MODEL_INFERENCE_VERIFIED:-false', admission)
    assert inference < proof < admission < gate
    assert 'LOCAL_MODEL_PROVIDER=ollama' in text[inference:admission]
    assert 'LOCAL_MODEL_PROVIDER:-' in text[admission:]
    assert 'reason=local_model_inference_unverified' in text[admission:]
    assert 'OPENROUTER_API_KEY' not in text[admission:text.index('- name: Run one bounded autonomous task', admission)]


def test_local_lfm3_policy_admission_remains_fail_closed():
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


def test_distributed_loop_task_client_receives_verified_lfm3_timeout():
    text = WORKFLOW.read_text(encoding="utf-8")
    task = text.index('- name: Run one bounded autonomous task')
    next_step = text.find('\n      - name:', task + 1)
    block = text[task:] if next_step < 0 else text[task:next_step]
    assert 'RSI_LOCAL_MODEL_TIMEOUT: "120"' in block

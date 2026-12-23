from pathlib import Path


WORKFLOW = Path(".github/workflows/distributed-autonomous-loop.yml")


def test_worker_step_uses_runner_verified_local_model_attestation():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    verify_marker = "- name: Install and verify Gemma 4 E2B on hosted CPU"
    worker_marker = "- name: Run one bounded autonomous task"

    assert verify_marker in workflow
    assert worker_marker in workflow
    verify_start = workflow.index(verify_marker)
    worker_start = workflow.index(worker_marker)
    assert verify_start < worker_start

    verify_step = workflow[verify_start:worker_start]
    assert 'echo "LOCAL_MODEL_INFERENCE_VERIFIED=true" >> "$GITHUB_ENV"' in verify_step

    worker_end = workflow.find("\n      - name:", worker_start + len(worker_marker))
    if worker_end == -1:
        worker_end = len(workflow)
    worker_step = workflow[worker_start:worker_end]
    env_start = worker_step.index("        env:")
    run_start = worker_step.index("        run:")
    worker_env = worker_step[env_start:run_start]

    # An explicit step-level env value overrides the verified GITHUB_ENV value.
    # The worker must inherit the attestation produced by the preceding smoke test.
    assert "LOCAL_MODEL_INFERENCE_VERIFIED:" not in worker_env

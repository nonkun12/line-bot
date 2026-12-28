from pathlib import Path


def test_three_worker_runtime_uses_signed_catalog_not_test_only_policy_mode() -> None:
    workflow = Path(".github/workflows/orca-three-worker-goal-runtime.yml").read_text(encoding="utf-8")
    assert "AUTONOMOUS_TEST_ADMISSION_POLICY: 'false'" in workflow
    assert 'test "$AUTONOMOUS_TEST_ADMISSION_POLICY" = false' in workflow
    assert "AUTONOMOUS_LOOP_TASK_CATALOG: .github/autonomous-loop-task-catalog.json" in workflow
    assert "test \"$ORCA_MULTI_LEASE_ENABLED\" = true" in workflow
    assert "test \"$ORCA_WORKER_ENABLED\" = true" in workflow

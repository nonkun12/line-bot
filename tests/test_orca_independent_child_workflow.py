from pathlib import Path


def test_parent_dispatches_only_verified_independent_child_runs():
    workflow = Path(".github/workflows/orca-three-worker-goal-runtime.yml").read_text(encoding="utf-8")
    assert "actions: write" in workflow
    assert "attestations: read" in workflow
    assert "CONFIRM_THREE_WORKER_EXECUTION: ${{ inputs.confirm_three_worker_execution }}" in workflow
    assert "scripts/orca_dispatch_independent_workers.py" in workflow
    assert "scripts.orca_child_batch_reconcile" in workflow
    assert "scripts/orca_runner_billing_guard.py" in workflow
    assert "ORCA_RUNNER_BILLING_GUARD_VERIFIED" in workflow
    assert "scripts/orca_budget_attestation.py" not in workflow
    assert "scripts/orca_multi_lease_goal_runtime_adapter.py" not in workflow
    # The fail-closed guard stays ahead of checkout and all queue/model work
    # until the external review and complete end-to-end evidence gate pass.
    guard = workflow.index("Hold live three-worker trial pending independent approval")
    checkout = workflow.index("Checkout trusted main")
    dispatch = workflow.index("scripts/orca_dispatch_independent_workers.py")
    assert guard < checkout < dispatch
    assert "BLOCKED: three-worker parent-child path is awaiting CI, REA, and independent review approval" in workflow


def test_child_workflow_requires_parent_nonce_slot_and_sigstore_attestation():
    workflow = Path(".github/workflows/orca-independent-worker.yml").read_text(encoding="utf-8")
    assert "confirm_child_execution" in workflow
    assert "parent_run_id" in workflow
    assert "correlation_id" in workflow
    assert "slot" in workflow
    assert "id-token: write" in workflow
    assert "attestations: write" in workflow
    assert "artifact-metadata: write" in workflow
    assert "actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6" in workflow
    assert "MAX_TASKS: '1'" in workflow
    assert "AUTO_APPLY_PATCH: 'false'" in workflow
    assert "AUTO_DEPLOY: 'false'" in workflow
    assert "orca_child_evidence_bundle.py" in workflow


def test_child_claim_is_blocked_until_three_real_child_runs_are_present():
    source = Path("scripts/orca_independent_child_worker.py").read_text(encoding="utf-8")
    assert "_wait_for_three_child_barrier" in source
    assert "three_child_dispatch_barrier_timeout" in source
    assert "_validate_parent_run" in source


def test_child_lease_exceeds_child_workflow_timeout():
    workflow = Path(".github/workflows/orca-independent-worker.yml").read_text(encoding="utf-8")
    adapter = Path("scripts/orca_independent_child_worker.py").read_text(encoding="utf-8")
    assert "timeout-minutes: 35" in workflow
    assert "lease_seconds=2400" in adapter


def test_parent_batch_attestor_is_bound_to_exact_source_run_attempt():
    workflow = Path(".github/workflows/orca-three-worker-failure-attestor.yml").read_text(encoding="utf-8")
    assert "parent=${{ github.event.workflow_run.id }}" in workflow
    assert "attempt=${{ github.event.workflow_run.run_attempt }}" in workflow
    assert "artifact-metadata: write" in workflow
    assert "--source-run-observed-at" in workflow
    assert "--source-run-completed-at" not in workflow


def test_parent_atomically_preclaims_three_real_child_run_leases():
    dispatcher = Path("scripts/orca_dispatch_independent_workers.py").read_text(encoding="utf-8")
    child = Path("scripts/orca_independent_child_worker.py").read_text(encoding="utf-8")
    runtime = Path("scripts/orca_multi_lease_runtime.py").read_text(encoding="utf-8")
    assert "_claim_three_child_tasks" in dispatcher
    assert "all(row.get(\"status\") == \"in_progress\" for row in chosen)" in dispatcher
    assert "max_claims=3" in dispatcher
    assert "lease_seconds=2400" in dispatcher
    assert "_wait_for_preclaimed_lease" in child
    assert "preclaimed_lease=preclaimed_lease" in child
    assert "preclaimed_lease: dict[str, Any] | None = None" in runtime
    assert "preclaimed_lease_binding_mismatch" in runtime

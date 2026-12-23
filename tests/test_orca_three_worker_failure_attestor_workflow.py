from pathlib import Path


def test_three_worker_runtime_uploads_exact_readback_evidence_bundle():
    workflow = Path(".github/workflows/orca-three-worker-goal-runtime.yml").read_text(encoding="utf-8")
    assert "ORCA_MULTI_LEASE_EVIDENCE_PATH: /tmp/orca-multi-lease-queue.json" in workflow
    assert "recovery-state/.autonomous-loop-state.json" in workflow
    assert "scripts.orca_three_worker_failure_evidence" in workflow
    assert "orca-three-worker-evidence-${{ github.run_id }}-${{ github.run_attempt }}" in workflow
    assert "recovery-ai-state-readback.json" in workflow


def test_three_worker_failure_attestor_is_source_run_bound_and_sigstore_signed():
    workflow = Path(".github/workflows/orca-three-worker-failure-attestor.yml").read_text(encoding="utf-8")
    assert "Orca Three-Worker Goal Runtime" in workflow
    assert "workflow_run.head_sha" in workflow
    assert "workflow_run.head_repository.full_name == github.repository" in workflow
    assert "SOURCE_RUN_ID" in workflow
    assert "SOURCE_RUN_ATTEMPT" in workflow
    assert "SOURCE_RUN_SHA" in workflow
    assert "orca-three-worker-evidence-" in workflow
    assert "scripts.orca_three_worker_failure_evidence" in workflow
    assert "actions/attest@" in workflow
    assert "attestations: write" in workflow

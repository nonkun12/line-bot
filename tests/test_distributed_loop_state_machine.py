import pytest

from core.distributed_loop_state_machine import (
    Capability,
    CapabilityKind,
    ExecutionOutcome,
    EvidenceManifest,
    FailureClass,
    LifecycleState,
    QueueState,
    ReportingOutcome,
    ResumeEvidence,
    RunIdentity,
    candidate_rea_match,
    capability_matches,
    classify_queue,
    execution_and_reporting_outcomes,
    execution_and_recovery_authorities_are_separate,
    transition,
    transition_allowed,
    resume_held_task,
)


def identity():
    return RunIdentity(
        run_id=532970,
        run_attempt=1,
        task_id="review-coverage-gap-example",
        task_spec_sha256="a" * 64,
        base_sha="b" * 40,
        approval_id="approval-123",
    )


def capability(kind, identity_value=None, *, verified=True, capability_id=None, nonce=None):
    return Capability(
        kind=kind,
        identity=identity_value or identity(),
        capability_id=capability_id or f"{kind.value.lower()}-cap",
        one_shot_nonce=nonce or f"{kind.value.lower()}-nonce",
        verified=verified,
        candidate_sha=("e" * 40 if kind is CapabilityKind.RESUME else None),
    )


def test_happy_path_lifecycle_is_explicit_and_ordered():
    states = [
        LifecycleState.DISCOVERED,
        LifecycleState.REVIEW_REQUIRED,
        LifecycleState.APPROVED,
        LifecycleState.ADMITTED,
        LifecycleState.RUNNING,
        LifecycleState.CANDIDATE_READY,
        LifecycleState.REA_PENDING,
        LifecycleState.REA_PASS,
        LifecycleState.COMMITTED_FOR_REVIEW,
        LifecycleState.COMPLETED,
    ]
    for current, target in zip(states, states[1:]):
        assert transition_allowed(current, target)
        assert transition(current, target) is target


@pytest.mark.parametrize(
    "current,target",
    [
        (LifecycleState.DISCOVERED, LifecycleState.RUNNING),
        (LifecycleState.REVIEW_REQUIRED, LifecycleState.ADMITTED),
        (LifecycleState.APPROVED, LifecycleState.COMPLETED),
        (LifecycleState.RUNNING, LifecycleState.REA_PASS),
        (LifecycleState.REA_HOLD, LifecycleState.RUNNING),
        (LifecycleState.HOLD, LifecycleState.APPROVED),
        (LifecycleState.COMPLETED, LifecycleState.RUNNING),
    ],
)
def test_illegal_transitions_fail_closed(current, target):
    assert not transition_allowed(current, target)
    with pytest.raises(ValueError, match="illegal lifecycle transition"):
        transition(current, target)


def test_queue_exhaustion_is_idle_not_a_failed_task_or_repair_trigger():
    result = classify_queue(eligible_count=0, proposal_count=2)
    assert result.queue_state is QueueState.IDLE
    assert result.execution_outcome is None
    assert result.failure_class is FailureClass.NO_ELIGIBLE_TASK
    assert result.eligible_count == 0
    assert result.proposal_count == 2


@pytest.mark.parametrize("eligible,proposals", [(-1, 0), (0, -1), (True, 0), (0, False)])
def test_queue_counts_reject_invalid_values(eligible, proposals):
    with pytest.raises(ValueError):
        classify_queue(eligible_count=eligible, proposal_count=proposals)


def test_rea_must_verify_exact_candidate_sha():
    candidate = "c" * 40
    assert candidate_rea_match(candidate, candidate)
    assert not candidate_rea_match(candidate, "d" * 40)
    assert not candidate_rea_match(candidate, "not-a-sha")
    assert not candidate_rea_match("", "")


def test_capability_must_be_verified_and_match_exact_identity_and_scope():
    expected = identity()
    execute = capability(CapabilityKind.EXECUTE)
    assert capability_matches(
        execute, required_kind=CapabilityKind.EXECUTE, expected_identity=expected
    )
    assert not capability_matches(
        capability(CapabilityKind.REPAIR), required_kind=CapabilityKind.EXECUTE,
        expected_identity=expected,
    )
    assert not capability_matches(
        capability(CapabilityKind.EXECUTE, verified=False),
        required_kind=CapabilityKind.EXECUTE, expected_identity=expected,
    )
    altered = RunIdentity(
        run_id=expected.run_id, run_attempt=expected.run_attempt,
        task_id="different-task", task_spec_sha256=expected.task_spec_sha256,
        base_sha=expected.base_sha, approval_id=expected.approval_id,
    )
    assert not capability_matches(
        capability(CapabilityKind.EXECUTE), required_kind=CapabilityKind.EXECUTE,
        expected_identity=altered,
    )


def test_execution_repair_and_resume_require_three_distinct_capabilities():
    expected = identity()
    execute = capability(CapabilityKind.EXECUTE)
    repair = capability(CapabilityKind.REPAIR)
    resume = capability(CapabilityKind.RESUME)
    assert execution_and_recovery_authorities_are_separate(
        execute, repair, resume, identity=expected
    )
    duplicate = capability(CapabilityKind.RESUME, capability_id=execute.capability_id)
    assert not execution_and_recovery_authorities_are_separate(
        execute, repair, duplicate, identity=expected
    )


def test_reporting_failure_does_not_rewrite_execution_outcome():
    result = execution_and_reporting_outcomes(
        ExecutionOutcome.COMPLETED, ReportingOutcome.FAILED
    )
    assert result == (ExecutionOutcome.COMPLETED, ReportingOutcome.FAILED)


def test_run_identity_rejects_malformed_sha_and_boolean_attempt():
    invalid = RunIdentity(
        run_id=1, run_attempt=True, task_id="task-1",
        task_spec_sha256="a" * 64, base_sha="b" * 40, approval_id="approval",
    )
    with pytest.raises(ValueError):
        invalid.validate()


def test_eligible_queue_is_ready_not_blocked_or_completed():
    result = classify_queue(eligible_count=1, proposal_count=0)
    assert result.queue_state is QueueState.READY
    assert result.execution_outcome is None
    assert result.failure_class is None
    assert result.eligible_count == 1


def test_hold_can_only_be_reopened_by_exact_verified_resume_capability():
    expected = identity()
    resume = capability(CapabilityKind.RESUME)
    evidence = ResumeEvidence(
        identity=expected,
        repaired_candidate_sha="e" * 40,
        rea_verified_sha="e" * 40,
        rea_receipt_sha256="f" * 64,
        durable_state_revision=7,
        durable_state_receipt_sha256="a" * 40,
        readback_sha256="b" * 64,
    )
    assert resume_held_task(
        LifecycleState.HOLD, LifecycleState.APPROVED, resume,
        expected_identity=expected, evidence=evidence,
    ) is LifecycleState.APPROVED
    with pytest.raises(ValueError, match="exact verified resume capability"):
        resume_held_task(
            LifecycleState.HOLD, LifecycleState.APPROVED,
            capability(CapabilityKind.EXECUTE), expected_identity=expected, evidence=evidence,
        )
    with pytest.raises(ValueError, match="exact verified resume capability"):
        resume_held_task(
            LifecycleState.HOLD, LifecycleState.APPROVED,
            capability(CapabilityKind.RESUME, verified=False), expected_identity=expected, evidence=evidence,
        )
    with pytest.raises(ValueError, match="HOLD -> APPROVED"):
        resume_held_task(
            LifecycleState.HOLD, LifecycleState.RUNNING, resume,
            expected_identity=expected, evidence=evidence,
        )


def test_evidence_manifest_requires_unique_safe_paths_and_sha256_digests():
    manifest = EvidenceManifest(
        identity(),
        (("failure/run.json", "c" * 64), ("failure/results.jsonl", "d" * 64)),
    )
    manifest.validate()
    with pytest.raises(ValueError, match="unique"):
        EvidenceManifest(identity(), (("same.json", "c" * 64), ("same.json", "d" * 64))).validate()
    with pytest.raises(ValueError, match="safe relative path"):
        EvidenceManifest(identity(), (("../escape.json", "c" * 64),)).validate()
    with pytest.raises(ValueError, match="SHA-256"):
        EvidenceManifest(identity(), (("run.json", "bad"),)).validate()


def test_resume_requires_candidate_bound_capability_and_exact_readback():
    expected = identity()
    evidence = ResumeEvidence(
        identity=expected,
        repaired_candidate_sha="e" * 40,
        rea_verified_sha="e" * 40,
        rea_receipt_sha256="f" * 64,
        durable_state_revision=7,
        durable_state_receipt_sha256="a" * 40,
        readback_sha256="b" * 64,
    )
    mismatched = capability(CapabilityKind.RESUME, nonce="different-nonce")
    mismatched = Capability(
        kind=mismatched.kind, identity=mismatched.identity,
        capability_id=mismatched.capability_id, one_shot_nonce=mismatched.one_shot_nonce,
        verified=True, candidate_sha="d" * 40,
    )
    with pytest.raises(ValueError, match="not bound to the repaired candidate SHA"):
        resume_held_task(
            LifecycleState.HOLD, LifecycleState.APPROVED, mismatched,
            expected_identity=expected, evidence=evidence,
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"rea_verified_sha": "d" * 40},
        {"rea_receipt_sha256": "bad"},
        {"durable_state_revision": 0},
        {"durable_state_receipt_sha256": "bad"},
        {"readback_sha256": "bad"},
    ],
)
def test_resume_rejects_missing_or_mismatched_repair_proof(changes):
    values = {
        "identity": identity(), "repaired_candidate_sha": "e" * 40,
        "rea_verified_sha": "e" * 40, "rea_receipt_sha256": "f" * 64,
        "durable_state_revision": 7, "durable_state_receipt_sha256": "a" * 40,
        "readback_sha256": "b" * 64,
    }
    values.update(changes)
    evidence = ResumeEvidence(**values)
    with pytest.raises(ValueError):
        resume_held_task(
            LifecycleState.HOLD, LifecycleState.APPROVED,
            capability(CapabilityKind.RESUME), expected_identity=identity(), evidence=evidence,
        )

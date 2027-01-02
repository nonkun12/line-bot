"""Pure Phase-A contract for the Distributed Loop / Recovery AI lifecycle.

This module has no I/O, dispatch, persistence, patching, or authorization side effects.
Cryptographic signature verification and durable readback remain responsibilities of
trusted adapters; this module only validates already-verified evidence structures.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re


_SHA1_RE = re.compile(r"[0-9a-f]{40}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class LifecycleState(str, Enum):
    DISCOVERED = "DISCOVERED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    ADMITTED = "ADMITTED"
    RUNNING = "RUNNING"
    CANDIDATE_READY = "CANDIDATE_READY"
    REA_PENDING = "REA_PENDING"
    REA_PASS = "REA_PASS"
    REA_HOLD = "REA_HOLD"
    COMMITTED_FOR_REVIEW = "COMMITTED_FOR_REVIEW"
    COMPLETED = "COMPLETED"
    HOLD = "HOLD"


class FailureClass(str, Enum):
    NO_ELIGIBLE_TASK = "NO_ELIGIBLE_TASK"
    ADMISSION_DENIED = "ADMISSION_DENIED"
    WORKER_PRE_EXECUTION_BLOCK = "WORKER_PRE_EXECUTION_BLOCK"
    WORKER_TASK_FAILURE = "WORKER_TASK_FAILURE"
    CANDIDATE_INVALID = "CANDIDATE_INVALID"
    REA_HOLD = "REA_HOLD"
    STATE_WRITE_FAILURE = "STATE_WRITE_FAILURE"
    STATE_READBACK_MISMATCH = "STATE_READBACK_MISMATCH"
    REPORTING_FAILURE = "REPORTING_FAILURE"
    UNKNOWN = "UNKNOWN"


class ExecutionOutcome(str, Enum):
    COMPLETED = "COMPLETED"
    READY = "READY"
    IDLE = "IDLE"
    BLOCKED = "BLOCKED"
    HOLD = "HOLD"


class ReportingOutcome(str, Enum):
    COMPLETE = "COMPLETE"
    DEGRADED = "DEGRADED"
    FAILED = "FAILED"


class CapabilityKind(str, Enum):
    EXECUTE = "EXECUTE"
    REPAIR = "REPAIR"
    RESUME = "RESUME"


@dataclass(frozen=True)
class RunIdentity:
    run_id: int
    run_attempt: int
    task_id: str
    task_spec_sha256: str
    base_sha: str
    approval_id: str

    def validate(self) -> None:
        if type(self.run_id) is not int or self.run_id <= 0:
            raise ValueError("run_id must be a positive integer")
        if type(self.run_attempt) is not int or self.run_attempt <= 0:
            raise ValueError("run_attempt must be a positive integer")
        if not isinstance(self.task_id, str) or not self.task_id.strip():
            raise ValueError("task_id is required")
        if not isinstance(self.approval_id, str) or not self.approval_id.strip():
            raise ValueError("approval_id is required")
        if not isinstance(self.task_spec_sha256, str) or not _SHA256_RE.fullmatch(self.task_spec_sha256):
            raise ValueError("task_spec_sha256 must be lowercase SHA-256")
        if not isinstance(self.base_sha, str) or not _SHA1_RE.fullmatch(self.base_sha):
            raise ValueError("base_sha must be lowercase Git SHA-1")


@dataclass(frozen=True)
class Capability:
    """A capability envelope already verified by a trusted signature adapter."""

    kind: CapabilityKind
    identity: RunIdentity
    capability_id: str
    one_shot_nonce: str
    verified: bool = False


@dataclass(frozen=True)
class QueueDisposition:
    execution_outcome: ExecutionOutcome
    failure_class: FailureClass | None
    eligible_count: int
    proposal_count: int


_ALLOWED_TRANSITIONS = {
    LifecycleState.DISCOVERED: {LifecycleState.REVIEW_REQUIRED, LifecycleState.HOLD},
    LifecycleState.REVIEW_REQUIRED: {LifecycleState.APPROVED, LifecycleState.HOLD},
    LifecycleState.APPROVED: {LifecycleState.ADMITTED, LifecycleState.HOLD},
    LifecycleState.ADMITTED: {LifecycleState.RUNNING, LifecycleState.HOLD},
    LifecycleState.RUNNING: {LifecycleState.CANDIDATE_READY, LifecycleState.HOLD},
    LifecycleState.CANDIDATE_READY: {LifecycleState.REA_PENDING, LifecycleState.HOLD},
    LifecycleState.REA_PENDING: {LifecycleState.REA_PASS, LifecycleState.REA_HOLD, LifecycleState.HOLD},
    LifecycleState.REA_PASS: {LifecycleState.COMMITTED_FOR_REVIEW, LifecycleState.HOLD},
    LifecycleState.COMMITTED_FOR_REVIEW: {LifecycleState.COMPLETED, LifecycleState.HOLD},
    LifecycleState.REA_HOLD: {LifecycleState.HOLD},
    LifecycleState.COMPLETED: set(),
    LifecycleState.HOLD: set(),
}


def transition_allowed(current: LifecycleState, target: LifecycleState) -> bool:
    if not isinstance(current, LifecycleState) or not isinstance(target, LifecycleState):
        return False
    return target in _ALLOWED_TRANSITIONS[current]


def transition(current: LifecycleState, target: LifecycleState) -> LifecycleState:
    if not transition_allowed(current, target):
        raise ValueError(f"illegal lifecycle transition: {current!s} -> {target!s}")
    return target


def classify_queue(*, eligible_count: int, proposal_count: int) -> QueueDisposition:
    for name, value in (("eligible_count", eligible_count), ("proposal_count", proposal_count)):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if eligible_count:
        return QueueDisposition(
            ExecutionOutcome.READY, None, eligible_count, proposal_count
        )
    if proposal_count:
        return QueueDisposition(
            ExecutionOutcome.IDLE, FailureClass.NO_ELIGIBLE_TASK, 0, proposal_count
        )
    return QueueDisposition(
        ExecutionOutcome.IDLE, FailureClass.NO_ELIGIBLE_TASK, 0, 0
    )


def candidate_rea_match(candidate_sha: str, rea_verified_sha: str) -> bool:
    return (
        isinstance(candidate_sha, str)
        and isinstance(rea_verified_sha, str)
        and bool(_SHA1_RE.fullmatch(candidate_sha))
        and candidate_sha == rea_verified_sha
    )


def capability_matches(
    capability: Capability,
    *,
    required_kind: CapabilityKind,
    expected_identity: RunIdentity,
) -> bool:
    """Check envelope scope only; caller must obtain it from a trusted verifier."""
    try:
        expected_identity.validate()
        capability.identity.validate()
    except (AttributeError, ValueError):
        return False
    return (
        isinstance(capability, Capability)
        and capability.verified is True
        and capability.kind is required_kind
        and capability.identity == expected_identity
        and isinstance(capability.capability_id, str)
        and bool(capability.capability_id.strip())
        and isinstance(capability.one_shot_nonce, str)
        and bool(capability.one_shot_nonce.strip())
    )


def execution_and_recovery_authorities_are_separate(
    execution: Capability,
    repair: Capability,
    resume: Capability,
    *,
    identity: RunIdentity,
) -> bool:
    return (
        capability_matches(execution, required_kind=CapabilityKind.EXECUTE, expected_identity=identity)
        and capability_matches(repair, required_kind=CapabilityKind.REPAIR, expected_identity=identity)
        and capability_matches(resume, required_kind=CapabilityKind.RESUME, expected_identity=identity)
        and len({execution.capability_id, repair.capability_id, resume.capability_id}) == 3
        and len({execution.one_shot_nonce, repair.one_shot_nonce, resume.one_shot_nonce}) == 3
    )


def execution_and_reporting_outcomes(
    execution: ExecutionOutcome,
    reporting: ReportingOutcome,
) -> tuple[ExecutionOutcome, ReportingOutcome]:
    """Keep reporting degradation orthogonal to execution truth."""
    if not isinstance(execution, ExecutionOutcome) or not isinstance(reporting, ReportingOutcome):
        raise ValueError("outcomes must use their respective enums")
    return execution, reporting

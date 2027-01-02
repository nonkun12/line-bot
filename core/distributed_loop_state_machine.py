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
    IDLE = "IDLE"
    BLOCKED = "BLOCKED"
    HOLD = "HOLD"


class QueueState(str, Enum):
    READY = "READY"
    IDLE = "IDLE"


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
        if not isinstance(self.task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", self.task_id):
            raise ValueError("task_id must be a safe 1-100 character identifier")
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
    # RESUME capabilities are additionally scoped to the exact repaired candidate.
    candidate_sha: str | None = None


@dataclass(frozen=True)
class ResumeEvidence:
    """Independent proof required before a held task can be re-approved."""

    identity: RunIdentity
    repaired_candidate_sha: str
    rea_verified_sha: str
    rea_receipt_sha256: str
    durable_state_revision: int
    durable_state_receipt_sha256: str
    readback_sha256: str

    def validate(self) -> None:
        self.identity.validate()
        if not candidate_rea_match(self.repaired_candidate_sha, self.rea_verified_sha):
            raise ValueError("resume evidence REA must verify the exact repaired candidate SHA")
        if not isinstance(self.rea_receipt_sha256, str) or not _SHA256_RE.fullmatch(self.rea_receipt_sha256):
            raise ValueError("resume evidence REA receipt digest must be lowercase SHA-256")
        if type(self.durable_state_revision) is not int or self.durable_state_revision < 1:
            raise ValueError("resume evidence durable state revision must be positive")
        if not isinstance(self.durable_state_receipt_sha256, str) or not _SHA256_RE.fullmatch(self.durable_state_receipt_sha256):
            raise ValueError("resume evidence durable state receipt must be lowercase SHA-256")
        if not isinstance(self.readback_sha256, str) or not _SHA256_RE.fullmatch(self.readback_sha256):
            raise ValueError("resume evidence readback digest must be lowercase SHA-256")


@dataclass(frozen=True)
class QueueDisposition:
    queue_state: QueueState
    execution_outcome: ExecutionOutcome | None
    failure_class: FailureClass | None
    eligible_count: int
    proposal_count: int


@dataclass(frozen=True)
class EvidenceManifest:
    identity: RunIdentity
    artifact_digests: tuple[tuple[str, str], ...]

    def validate(self) -> None:
        self.identity.validate()
        if not isinstance(self.artifact_digests, tuple) or not self.artifact_digests:
            raise ValueError("at least one artifact digest is required")
        names = []
        for item in self.artifact_digests:
            if not isinstance(item, tuple) or len(item) != 2:
                raise ValueError("artifact digest entries must be (name, sha256) pairs")
            name, digest = item
            if (
                not isinstance(name, str)
                or not name
                or name.startswith("/")
                or "\\" in name
                or any(part in {"", ".", ".."} for part in name.split("/"))
            ):
                raise ValueError("artifact name must be a safe relative path")
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                raise ValueError("artifact digest must be lowercase SHA-256")
            names.append(name)
        if len(names) != len(set(names)):
            raise ValueError("artifact names must be unique")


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
            QueueState.READY, None, None, eligible_count, proposal_count
        )
    return QueueDisposition(
        QueueState.IDLE, None, FailureClass.NO_ELIGIBLE_TASK, 0, proposal_count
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
    if not isinstance(capability, Capability) or not isinstance(expected_identity, RunIdentity):
        return False
    try:
        expected_identity.validate()
        capability.identity.validate()
    except (AttributeError, ValueError):
        return False
    return (
        capability.verified is True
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



def resume_held_task(
    current: LifecycleState,
    target: LifecycleState,
    resume_capability: Capability,
    *,
    expected_identity: RunIdentity,
    evidence: ResumeEvidence,
) -> LifecycleState:
    """Permit HOLD -> APPROVED only with separate approval and verified repair evidence.

    The trusted adapter must also consume the one-shot nonce atomically; this
    pure contract checks exact scope and does not claim nonce consumption.
    """
    if current is not LifecycleState.HOLD or target is not LifecycleState.APPROVED:
        raise ValueError("resume capability only permits HOLD -> APPROVED")
    if not isinstance(evidence, ResumeEvidence):
        raise ValueError("independent REA and durable readback evidence required")
    evidence.validate()
    if evidence.identity != expected_identity:
        raise ValueError("resume evidence task identity mismatch")
    if not capability_matches(
        resume_capability,
        required_kind=CapabilityKind.RESUME,
        expected_identity=expected_identity,
    ):
        raise ValueError("exact verified resume capability required")
    if resume_capability.candidate_sha != evidence.repaired_candidate_sha:
        raise ValueError("resume capability is not bound to the repaired candidate SHA")
    return LifecycleState.APPROVED

def execution_and_reporting_outcomes(
    execution: ExecutionOutcome,
    reporting: ReportingOutcome,
) -> tuple[ExecutionOutcome, ReportingOutcome]:
    """Keep reporting degradation orthogonal to execution truth."""
    if not isinstance(execution, ExecutionOutcome) or not isinstance(reporting, ReportingOutcome):
        raise ValueError("outcomes must use their respective enums")
    return execution, reporting

"""Fail-closed preflight for attestation-backed Orca retry admission.

This module verifies the complete source identity and durable Recovery AI HOLD
before a caller may consider a retry. It is intentionally read-only: a successful
preflight is not a dispatch, retry, patch, merge, or deploy authorization.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

_SHA = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_RUN_ID = re.compile(r"[1-9][0-9]{0,19}")
_TASK_ID = re.compile(r"[A-Za-z0-9._-]{1,100}")
_WORKER_RUN_ID = re.compile(r"([1-9][0-9]{0,19}):([1-3])")


class RetryAdmissionError(ValueError):
    """Retry evidence is incomplete, stale, mismatched, or untrusted."""


def _object(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise RetryAdmissionError("retry_evidence_unreadable") from None
    if not isinstance(value, dict):
        raise RetryAdmissionError("retry_evidence_root_invalid")
    return value


def _aware_timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise RetryAdmissionError("recovery_timestamp_missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise RetryAdmissionError("recovery_timestamp_invalid") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise RetryAdmissionError("recovery_timestamp_timezone_missing")
    return parsed.astimezone(timezone.utc)


def _validate_identity(identity: dict[str, Any]) -> dict[str, Any]:
    required = (
        "repository", "source_workflow_path", "source_run_id",
        "source_run_attempt", "source_run_sha", "task_id",
        "worker_run_id", "lease_id", "queue_evidence_sha256",
    )
    if any(key not in identity for key in required):
        raise RetryAdmissionError("source_failure_identity_incomplete")
    if not isinstance(identity["repository"], str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", identity["repository"]
    ):
        raise RetryAdmissionError("source_repository_invalid")
    if identity["source_workflow_path"] not in {".github/workflows/distributed-autonomous-loop.yml", ".github/workflows/orca-three-worker-goal-runtime.yml"}:
        raise RetryAdmissionError("source_workflow_path_invalid")
    if not isinstance(identity["source_run_id"], str) or not _RUN_ID.fullmatch(identity["source_run_id"]):
        raise RetryAdmissionError("source_run_id_invalid")
    if type(identity["source_run_attempt"]) is not int or identity["source_run_attempt"] < 1:
        raise RetryAdmissionError("source_run_attempt_invalid")
    if not isinstance(identity["source_run_sha"], str) or not _SHA.fullmatch(identity["source_run_sha"]):
        raise RetryAdmissionError("source_run_sha_invalid")
    if not isinstance(identity["task_id"], str) or not _TASK_ID.fullmatch(identity["task_id"]):
        raise RetryAdmissionError("task_id_invalid")
    worker = identity["worker_run_id"]
    match = _WORKER_RUN_ID.fullmatch(worker) if isinstance(worker, str) else None
    if not match or match.group(1) != identity["source_run_id"]:
        raise RetryAdmissionError("worker_run_id_source_mismatch")
    if not isinstance(identity["lease_id"], str) or not _HEX64.fullmatch(identity["lease_id"]):
        raise RetryAdmissionError("lease_id_invalid")
    if not isinstance(identity["queue_evidence_sha256"], str) or not _HEX64.fullmatch(identity["queue_evidence_sha256"]):
        raise RetryAdmissionError("queue_evidence_digest_invalid")
    return {key: identity[key] for key in required}


def preflight_retry_admission(
    readback_path: str | Path,
    *,
    identity: dict[str, Any],
    verifier: Callable[..., dict[str, Any]] | None = None,
    now: datetime | None = None,
    gh_token: str | None = None,
) -> dict[str, Any]:
    """Return a read-only evidence decision; never dispatch or authorize a retry."""
    try:
        bound = _validate_identity(identity)
        durable = _object(Path(readback_path))
        recovery = durable.get("recovery_ai")
        if not isinstance(recovery, dict):
            raise RetryAdmissionError("durable_recovery_ai_missing")
        tasks = recovery.get("tasks")
        record = tasks.get(bound["task_id"]) if isinstance(tasks, dict) else None
        if not isinstance(record, dict):
            raise RetryAdmissionError("durable_recovery_task_missing")
        if record.get("held") is not True or record.get("last_decision_action") != "HOLD":
            raise RetryAdmissionError("durable_recovery_hold_not_active")
        source_binding = record.get("source_failure_evidence")
        if not isinstance(source_binding, dict):
            raise RetryAdmissionError("durable_source_failure_binding_missing")
        expected_binding = {
            "schema_version": 1,
            "repository": bound["repository"],
            "source_workflow_path": bound["source_workflow_path"],
            "source_run_id": bound["source_run_id"],
            "source_run_attempt": bound["source_run_attempt"],
            "source_run_sha": bound["source_run_sha"],
            "task_id": bound["task_id"],
            "worker_run_id": bound["worker_run_id"],
            "lease_id": bound["lease_id"],
            "queue_evidence_sha256": bound["queue_evidence_sha256"],
        }
        if source_binding != expected_binding:
            raise RetryAdmissionError("durable_source_failure_binding_mismatch")

        observed_now = now or datetime.now(timezone.utc)
        if observed_now.tzinfo is None or observed_now.utcoffset() is None:
            raise RetryAdmissionError("admission_clock_timezone_missing")
        updated_at = _aware_timestamp(recovery.get("state_updated_at"))
        age = observed_now.astimezone(timezone.utc) - updated_at
        if age > timedelta(minutes=30):
            raise RetryAdmissionError("recovery_readback_stale")
        if age < -timedelta(seconds=120):
            raise RetryAdmissionError("recovery_readback_from_future")

        if verifier is None:
            try:
                from scripts.orca_failure_evidence_attestation import verify_source_failure_attestation
                verifier = verify_source_failure_attestation
            except Exception:
                raise RetryAdmissionError("attestation_verifier_unavailable") from None
        if not callable(verifier):
            raise RetryAdmissionError("attestation_verifier_unavailable")
        manifest = verifier(
            repository=bound["repository"],
            worker_run_id=bound["worker_run_id"],
            task_id=bound["task_id"],
            base_sha=bound["source_run_sha"],
            lease_id=bound["lease_id"],
            queue_evidence_sha256=bound["queue_evidence_sha256"],
            gh_token=gh_token,
            source_workflow_path=bound["source_workflow_path"],
            expected_run_attempt=bound["source_run_attempt"],
        )
        if not isinstance(manifest, dict):
            raise RetryAdmissionError("attestation_manifest_invalid")
        manifest_tasks = manifest.get("task_ids")
        if not isinstance(manifest_tasks, list) or (
            manifest.get("source_repository") != bound["repository"]
            or manifest.get("source_run_id") != int(bound["source_run_id"])
            or manifest.get("source_run_attempt") != bound["source_run_attempt"]
            or manifest.get("source_run_sha") != bound["source_run_sha"]
            or manifest.get("source_workflow_path") != bound["source_workflow_path"]
            or manifest.get("lease_id") != bound["lease_id"]
            or manifest.get("queue_evidence_sha256") != bound["queue_evidence_sha256"]
            or bound["task_id"] not in manifest_tasks
        ):
            raise RetryAdmissionError("attestation_source_identity_mismatch")
        return {
            "status": "VERIFIED_FOR_REVIEW",
            "reason_code": "source_failure_evidence_verified",
            "task_id": bound["task_id"],
            "source_run_id": bound["source_run_id"],
            "source_run_attempt": bound["source_run_attempt"],
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }
    except RetryAdmissionError as exc:
        return {
            "status": "HOLD",
            "reason_code": str(exc),
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }
    except Exception:
        return {
            "status": "HOLD",
            "reason_code": "attestation_verification_failed",
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }

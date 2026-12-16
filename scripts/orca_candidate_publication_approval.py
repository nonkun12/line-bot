"""Narrow Ed25519 authorization for publishing one isolated REA candidate ref.

This approval authorizes only creation of the exact task-scoped candidate branch
and commit identified by its immutable digests. It does not authorize executing
a worker, applying a patch to a protected branch, merging, deploying, or clearing
any safety hold. Replay prevention is supplied by the durable caller.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import datetime, timezone
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


class CandidatePublicationApprovalError(ValueError):
    """A candidate-publication approval is invalid or outside its exact scope."""


_SCHEMA = "orca-candidate-publication-v1"
_WORKFLOW = ".github/workflows/distributed-autonomous-loop.yml"
_FIELDS = (
    "schema", "approval_id", "action", "repository_full_name",
    "source_workflow", "source_event", "source_run_id", "task_id",
    "lease_id", "base_sha", "worker_produced_sha", "candidate_branch",
    "patch_sha256", "changed_paths", "issued_at", "expires_at", "key_id",
)
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_TASK = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")


def canonical_candidate_publication_payload(approval: dict[str, Any]) -> bytes:
    if not isinstance(approval, dict) or set(approval) != set(_FIELDS) | {"signature"}:
        raise CandidatePublicationApprovalError("approval_fields_invalid")
    return json.dumps(
        {key: approval[key] for key in _FIELDS},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def _time(value: Any, field: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise CandidatePublicationApprovalError(f"{field}_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise CandidatePublicationApprovalError(f"{field}_invalid") from None
    if parsed.tzinfo is None:
        raise CandidatePublicationApprovalError(f"{field}_timezone_missing")
    return parsed.astimezone(timezone.utc)


def verify_candidate_publication_approval(
    approval: dict[str, Any],
    candidate: dict[str, Any],
    *,
    repository_full_name: str,
    source_run_id: int,
    source_event: str,
    public_keys: dict[str, str],
    consumed_approval_ids: list[str] | tuple[str, ...] = (),
    now: datetime | None = None,
    max_ttl_seconds: int = 1800,
) -> bool:
    """Verify a one-time approval bound to one exact candidate branch and patch."""
    try:
        payload = canonical_candidate_publication_payload(approval)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, CandidatePublicationApprovalError):
            raise
        raise CandidatePublicationApprovalError("approval_payload_invalid") from None

    if not isinstance(candidate, dict) or not isinstance(public_keys, dict):
        raise CandidatePublicationApprovalError("verification_input_invalid")
    if not isinstance(repository_full_name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository_full_name):
        raise CandidatePublicationApprovalError("repository_identity_invalid")
    if type(source_run_id) is not int or source_run_id <= 0 or source_run_id >= 10**20:
        raise CandidatePublicationApprovalError("source_run_id_invalid")
    if source_event not in {"workflow_dispatch", "issue_comment"}:
        raise CandidatePublicationApprovalError("source_event_invalid")

    if approval["schema"] != _SCHEMA or approval["action"] != "publish_rea_candidate":
        raise CandidatePublicationApprovalError("approval_action_invalid")
    for field in ("approval_id", "key_id"):
        if not isinstance(approval[field], str) or not approval[field].strip():
            raise CandidatePublicationApprovalError(f"{field}_invalid")
    approval_id = approval["approval_id"]
    if approval_id in consumed_approval_ids:
        raise CandidatePublicationApprovalError("approval_replay_rejected")

    task_id = candidate.get("task_id")
    if not isinstance(task_id, str) or not _TASK.fullmatch(task_id):
        raise CandidatePublicationApprovalError("candidate_task_id_invalid")
    expected_branch = f"rea-candidate/{source_run_id}/{task_id}"
    if (
        approval["repository_full_name"] != repository_full_name
        or approval["source_workflow"] != _WORKFLOW
        or approval["source_event"] != source_event
        or type(approval["source_run_id"]) is not int
        or approval["source_run_id"] != source_run_id
        or approval["task_id"] != task_id
        or approval["candidate_branch"] != expected_branch
        or candidate.get("candidate_branch") != expected_branch
    ):
        raise CandidatePublicationApprovalError("candidate_identity_mismatch")

    for field in ("lease_id", "patch_sha256"):
        value = candidate.get(field)
        pattern = _SHA64 if field in {"lease_id", "patch_sha256"} else _SHA40
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise CandidatePublicationApprovalError(f"candidate_{field}_invalid")
        if approval[field] != value:
            raise CandidatePublicationApprovalError("candidate_digest_or_lease_mismatch")
    for field in ("base_sha", "worker_produced_sha"):
        value = candidate.get(field)
        if not isinstance(value, str) or not _SHA40.fullmatch(value):
            raise CandidatePublicationApprovalError(f"candidate_{field}_invalid")
        if approval[field] != value:
            raise CandidatePublicationApprovalError("candidate_sha_mismatch")

    paths = candidate.get("changed_paths")
    if (
        not isinstance(paths, list) or not paths
        or any(not isinstance(path, str) or not path.startswith("tests/")
               or "\\" in path or ".." in path.split("/") or "*" in path
               for path in paths)
        or len(paths) != len(set(paths))
        or paths != sorted(paths)
        or approval["changed_paths"] != paths
    ):
        raise CandidatePublicationApprovalError("candidate_paths_invalid")

    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise CandidatePublicationApprovalError("verification_clock_timezone_missing")
    current = current.astimezone(timezone.utc)
    issued = _time(approval["issued_at"], "issued_at")
    expires = _time(approval["expires_at"], "expires_at")
    ttl = (expires - issued).total_seconds()
    if issued > current or ttl <= 0 or ttl > max_ttl_seconds or expires <= current:
        raise CandidatePublicationApprovalError("approval_expired_or_ttl_invalid")

    encoded_key = public_keys.get(approval["key_id"])
    try:
        if not isinstance(encoded_key, str) or not encoded_key:
            raise ValueError("untrusted_key")
        key_bytes = base64.b64decode(encoded_key, validate=True)
        signature = base64.b64decode(approval["signature"], validate=True)
        if len(key_bytes) != 32 or len(signature) != 64:
            raise ValueError("invalid_ed25519_length")
        Ed25519PublicKey.from_public_bytes(key_bytes).verify(signature, payload)
    except (ValueError, TypeError, binascii.Error, InvalidSignature):
        raise CandidatePublicationApprovalError("approval_signature_invalid") from None
    return True



def verify_three_worker_candidate_publication_batch(
    candidate_plan: dict[str, Any],
    approvals_by_task: dict[str, dict[str, Any]],
    *,
    repository_full_name: str,
    source_event: str,
    public_keys: dict[str, str],
    consumed_approval_ids: list[str] | tuple[str, ...] = (),
    now: datetime | None = None,
) -> dict[str, Any]:
    """Preflight all three signatures as one batch; never authorize a partial batch.

    The caller must atomically reserve/consume the returned approval IDs in its
    durable state before it performs any candidate-ref write. This pure function
    performs no persistence or Git operation.
    """
    if not isinstance(candidate_plan, dict) or not isinstance(approvals_by_task, dict):
        raise CandidatePublicationApprovalError("batch_input_invalid")
    candidates = candidate_plan.get("candidates")
    source_run_id = candidate_plan.get("source_run_id")
    if (
        candidate_plan.get("status") != "THREE_WORKER_CANDIDATES_PENDING_SIGNED_PUBLICATION_AUTHORIZATION"
        or type(source_run_id) is not int
        or not isinstance(candidates, list) or len(candidates) != 3
        or len(approvals_by_task) != 3
    ):
        raise CandidatePublicationApprovalError("exact_three_candidate_batch_required")

    task_ids = [row.get("task_id") if isinstance(row, dict) else None for row in candidates]
    if (
        any(not isinstance(task_id, str) or not _TASK.fullmatch(task_id) for task_id in task_ids)
        or len(set(task_ids)) != 3
        or set(approvals_by_task) != set(task_ids)
    ):
        raise CandidatePublicationApprovalError("candidate_batch_task_identity_invalid")

    approval_ids = []
    verified = []
    # Verify every signature before returning any positive batch result.
    for candidate in sorted(candidates, key=lambda row: row["task_id"]):
        approval = approvals_by_task[candidate["task_id"]]
        verify_candidate_publication_approval(
            approval, candidate,
            repository_full_name=repository_full_name,
            source_run_id=source_run_id,
            source_event=source_event,
            public_keys=public_keys,
            consumed_approval_ids=consumed_approval_ids,
            now=now,
        )
        approval_ids.append(approval["approval_id"])
        verified.append({
            "task_id": candidate["task_id"],
            "candidate_branch": candidate["candidate_branch"],
            "lease_id": candidate["lease_id"],
            "patch_sha256": candidate["patch_sha256"],
            "candidate_publication_preflight_verified": True,
            "candidate_publication_authorized": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        })
    if len(set(approval_ids)) != 3 or set(approval_ids) & set(consumed_approval_ids):
        raise CandidatePublicationApprovalError("approval_id_reused_in_batch")

    return {
        "status": "THREE_WORKER_PUBLICATION_PREFLIGHT_VERIFIED_PENDING_ATOMIC_RESERVATION",
        "source_run_id": source_run_id,
        "candidates": verified,
        "approval_ids_to_reserve": sorted(approval_ids),
        "candidate_publication_preflight_verified": True,
        "candidate_publication_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }

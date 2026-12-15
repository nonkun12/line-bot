"""Fail-closed policy for bounded autonomous Loop continuation.

This module decides eligibility only. It does not dispatch workflows, grant task
approval, clear REA HOLD, approve PRs, merge, or deploy. The caller must atomically
claim the returned idempotency key in durable storage before dispatching.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any

SCHEMA_VERSION = 1
MAX_CHAIN_CYCLES = 3
MAX_EVIDENCE_AGE_SECONDS = 15 * 60
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_TASK_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,99}$")


def canonical_payload(evidence: object) -> bytes:
    """Serialize signed evidence deterministically, excluding its signature."""
    if not isinstance(evidence, dict):
        raise ValueError("evidence must be an object")
    payload = {key: value for key, value in evidence.items() if key != "signature"}
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")


def sign_evidence(evidence: object, key: bytes) -> str:
    """Return HMAC-SHA256 for evidence; key must be a secret, never a repo value."""
    if not isinstance(key, bytes) or len(key) < 32:
        raise ValueError("continuation signing key must contain at least 32 bytes")
    return hmac.new(key, canonical_payload(evidence), hashlib.sha256).hexdigest()


def verify_signature(evidence: object, key: bytes) -> bool:
    if not isinstance(evidence, dict) or not isinstance(evidence.get("signature"), str):
        return False
    try:
        expected = sign_evidence(evidence, key)
    except (TypeError, ValueError):
        return False
    return hmac.compare_digest(evidence["signature"], expected)


def evaluate_continuation(
    evidence: object,
    *,
    key: bytes,
    expected_sha: str,
    now: int,
    chain_enabled: bool,
    emergency_stop: bool,
    billing_guard_confirmed: bool,
    budget_ok: bool,
    next_task_available: bool,
    duplicate_dispatch: bool,
) -> dict[str, Any]:
    """Return CONTINUE only for fresh, signed, fully verified one-task evidence."""
    def stop(reason: str) -> dict[str, Any]:
        return {
            "decision": "STOP",
            "reason": reason,
            "dispatch_authorized": False,
            "merge_authorized": False,
            "deploy_authorized": False,
        }

    if not chain_enabled:
        return stop("chain_disabled")
    if emergency_stop:
        return stop("emergency_stop")
    if not billing_guard_confirmed:
        return stop("billing_guard_unconfirmed")
    if not budget_ok:
        return stop("budget_limit")
    if duplicate_dispatch:
        return stop("duplicate_dispatch")
    if not next_task_available:
        return stop("no_next_task")
    if not isinstance(expected_sha, str) or not _SHA_RE.fullmatch(expected_sha):
        return stop("expected_sha_invalid")
    if not verify_signature(evidence, key):
        return stop("signature_invalid")

    assert isinstance(evidence, dict)  # narrowed by verify_signature
    issued_at = evidence.get("issued_at")
    expires_at = evidence.get("expires_at")
    source_run_id = evidence.get("source_run_id")
    cycle_index = evidence.get("cycle_index")
    max_cycles = evidence.get("max_cycles")
    task_id = evidence.get("task_id")
    produced_sha = evidence.get("produced_sha")

    if evidence.get("schema_version") != SCHEMA_VERSION:
        return stop("schema_version_invalid")
    if type(issued_at) is not int or type(expires_at) is not int:
        return stop("timestamp_invalid")
    if issued_at > now or expires_at <= now or expires_at <= issued_at:
        return stop("evidence_expired_or_future")
    if expires_at - issued_at > MAX_EVIDENCE_AGE_SECONDS:
        return stop("evidence_ttl_exceeds_limit")
    if type(source_run_id) is not int or source_run_id <= 0:
        return stop("source_run_invalid")
    if type(cycle_index) is not int or type(max_cycles) is not int:
        return stop("cycle_limit_invalid")
    if max_cycles != MAX_CHAIN_CYCLES or not 1 <= cycle_index < max_cycles:
        return stop("cycle_limit_reached_or_invalid")
    if not isinstance(task_id, str) or not _TASK_RE.fullmatch(task_id):
        return stop("task_id_invalid")
    if not isinstance(produced_sha, str) or not _SHA_RE.fullmatch(produced_sha):
        return stop("produced_sha_invalid")
    if not hmac.compare_digest(produced_sha, expected_sha):
        return stop("source_sha_mismatch")

    # This is intentionally stricter than the current REA reconciler. In
    # particular VERIFIED_PENDING_REVIEW and HOLD can never authorize chaining.
    if evidence.get("final_outcome") != "PASS":
        return stop("source_loop_not_pass")
    task_status = evidence.get("task_status")
    if not isinstance(task_status, str) or task_status not in {"PASS", "NO_CHANGE"}:
        return stop("task_status_not_eligible")
    if type(evidence.get("task_count")) is not int or evidence["task_count"] != 1:
        return stop("exactly_one_task_required")
    if evidence.get("rea_status") != "PASS":
        return stop("rea_not_passed")
    if evidence.get("human_review_required") is not False:
        return stop("human_review_required")
    if evidence.get("hold_clear_authorized") is not False:
        return stop("hold_clear_authority_must_not_be_inherited")
    if evidence.get("merge_authorized") is not False:
        return stop("merge_authority_must_not_be_inherited")
    if evidence.get("deploy_authorized") is not False:
        return stop("deploy_authority_must_not_be_inherited")

    return {
        "decision": "CONTINUE",
        "reason": "all_source_evidence_gates_passed",
        "dispatch_authorized": True,
        "merge_authorized": False,
        "deploy_authorized": False,
        "next_cycle_index": cycle_index + 1,
        "max_cycles": MAX_CHAIN_CYCLES,
        "source_run_id": source_run_id,
        "task_id": task_id,
        "source_sha": produced_sha,
        "idempotency_key": f"loop-chain:{source_run_id}:{cycle_index + 1}:{produced_sha}",
        "requires_fresh_task_approval": True,
        "requires_fresh_stop_and_billing_checks": True,
    }

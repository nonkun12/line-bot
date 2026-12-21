"""CAS-backed concurrent execution bridge for up to three Orca Goal Runtime workers.

Claims are committed once before execution. Each worker gets a caller-provisioned,
unique worktree and isolated Goal Runtime state/results paths. Worker failures are
recorded independently; no task is automatically re-executed or merged.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import PurePosixPath
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from scripts.orca_multi_lease_queue import (
    MultiLeaseError, claim_batch, complete_lease, fail_lease, quarantine_lease,
)
from scripts.orca_worker_bridge import resolve_claimed_instruction, validate_worker_receipt
from scripts.orca_github_multi_lease_store import MultiLeaseStateConflict


class MultiLeaseRuntimeError(RuntimeError):
    """The parallel queue could not safely claim or finalize work."""


def _safe_failure_reason_code(exc: Exception) -> str:
    """Expose only repository-style error codes, never arbitrary exception text."""
    message = str(exc)
    if re.fullmatch(r"[a-z][a-z0-9_]{2,79}", message):
        return message
    return "unclassified"


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _transition(store, lease: dict, evidence_sha256: str, *, success: bool,
                now=None, max_cas_attempts: int = 3) -> None:
    """Commit one already-executed lease transition; never rerun worker code."""
    for attempt in range(max_cas_attempts):
        ref_sha, state = store.load()
        try:
            if success:
                updated = complete_lease(
                    state, expected_revision=state["revision"],
                    lease_id=lease["lease_id"], owner=lease["owner"],
                    run_id=lease["run_id"], base_sha=lease["base_sha"],
                    evidence_sha256=evidence_sha256, now=now,
                )
            else:
                updated = fail_lease(
                    state, expected_revision=state["revision"],
                    lease_id=lease["lease_id"], owner=lease["owner"],
                    run_id=lease["run_id"], base_sha=lease["base_sha"],
                    evidence_sha256=evidence_sha256, retryable=False, now=now,
                )
        except MultiLeaseError:
            # An ambiguous prior commit may already have recorded this exact receipt.
            existing = next(
                (row for row in state["results"] if row.get("lease_id") == lease["lease_id"]),
                None,
            )
            expected_status = "completed" if success else "failed"
            if existing and existing.get("status") == expected_status and existing.get("evidence_sha256") == evidence_sha256:
                return
            raise
        try:
            store.commit(expected_ref_sha=ref_sha, new_state=updated)
            return
        except MultiLeaseStateConflict:
            if attempt + 1 == max_cas_attempts:
                raise
            # Safe: only the idempotent queue transition is retried, never the worker.
    raise MultiLeaseRuntimeError("lease_transition_cas_exhausted")


def _quarantine(store, lease: dict, reason: str, *, now=None, max_cas_attempts: int = 3) -> None:
    """Persist an unresolved execution as quarantined without releasing its lease."""
    for attempt in range(max_cas_attempts):
        ref_sha, state = store.load()
        try:
            updated = quarantine_lease(
                state, expected_revision=state["revision"],
                lease_id=lease["lease_id"], owner=lease["owner"],
                run_id=lease["run_id"], base_sha=lease["base_sha"],
                reason=reason, now=now,
            )
        except MultiLeaseError:
            task = next((row for row in state["tasks"] if row.get("task_id") == lease["task_id"]), None)
            if (
                task and task.get("status") == "quarantined"
                and task.get("active_lease_id") == lease["lease_id"]
            ):
                return
            raise
        try:
            store.commit(expected_ref_sha=ref_sha, new_state=updated)
            return
        except MultiLeaseStateConflict:
            if attempt + 1 == max_cas_attempts:
                raise
    raise MultiLeaseRuntimeError("lease_quarantine_cas_exhausted")


def _patch_envelope(receipt: dict[str, Any], allowed_paths: list[str]) -> dict[str, Any] | None:
    encoded = receipt.get("patch_base64")
    digest = receipt.get("patch_sha256")
    changed = receipt.get("changed_paths")
    if encoded is None and digest is None and changed is None:
        return None
    if not isinstance(encoded, str) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise MultiLeaseRuntimeError("worker_patch_envelope_invalid")
    try:
        patch = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        raise MultiLeaseRuntimeError("worker_patch_encoding_invalid") from None
    if len(patch) > 1_000_000 or hashlib.sha256(patch).hexdigest() != digest:
        raise MultiLeaseRuntimeError("worker_patch_digest_or_size_invalid")
    if not isinstance(changed, list) or any(not isinstance(path, str) for path in changed):
        raise MultiLeaseRuntimeError("worker_changed_paths_invalid")
    for path in changed:
        candidate = PurePosixPath(path)
        if (candidate.is_absolute() or ".." in candidate.parts or "\\" in path
                or not any(path == scope or path.startswith(scope.rstrip("/") + "/") for scope in allowed_paths)):
            raise MultiLeaseRuntimeError("worker_patch_scope_invalid")
    return {"patch_base64": encoded, "patch_sha256": digest, "changed_paths": sorted(changed)}


def _provisional_result(task: dict[str, Any], receipt: Any) -> dict[str, Any] | None:
    """Recognize the existing Goal Runtime provisional REA hold without finalizing its lease."""
    if not isinstance(receipt, dict):
        return None
    result = receipt.get("result")
    if not isinstance(result, dict) or result.get("status") != "BLOCKED":
        return None
    if (
        result.get("finalization_state") != "PROVISIONAL"
        or result.get("failure_reason") != "rea_artifact_hold"
    ):
        return None
    if (
        receipt.get("task_id") != task.get("task_id")
        or receipt.get("base_sha") != task.get("base_sha")
        or receipt.get("instruction_sha256") != task.get("instruction_sha256")
        or receipt.get("allowed_paths") != task.get("allowed_paths")
        or result.get("task_id") != task.get("task_id")
        or result.get("base_sha") != task.get("base_sha")
        or result.get("orca_lease") != task.get("orca_lease")
    ):
        raise MultiLeaseRuntimeError("provisional_receipt_identity_mismatch")
    produced_sha = result.get("produced_sha")
    nonce = result.get("run_nonce")
    if not isinstance(produced_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", produced_sha):
        raise MultiLeaseRuntimeError("provisional_candidate_sha_invalid")
    lease_binding = task.get("orca_lease")
    if (
        not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce)
        or not isinstance(lease_binding, dict)
        or nonce != lease_binding.get("run_nonce")
    ):
        raise MultiLeaseRuntimeError("provisional_run_nonce_mismatch")
    return {"produced_sha": produced_sha, "run_nonce": nonce}


def run_parallel(
    *,
    store,
    workers: list[dict[str, str]],
    catalog: dict[str, Any],
    expected_base_sha: str,
    approval_verifier: Callable,
    worker_factory: Callable,
    max_workers: int = 3,
    lease_seconds: int = 900,
    now=None,
    receipt_validator: Callable = validate_worker_receipt,
    completion_attestation_envelope_provider: Callable | None = None,
    completion_attestation_identity_provider: Callable | None = None,
    completion_attestation_signature_verifier: Callable | None = None,
    completion_attestation_replay_guard: Callable | None = None,
) -> dict[str, Any]:
    """Claim up to three tasks atomically, then execute them concurrently.

    worker_factory(task, lease, instruction, allowed_paths) must return an
    object exposing run_claimed_task(task=..., instruction=..., allowed_paths=...).
    It must bind that worker to a unique worktree and unique Goal Runtime files.
    """
    if not all(callable(item) for item in (
        completion_attestation_envelope_provider,
        completion_attestation_identity_provider,
        completion_attestation_signature_verifier,
        completion_attestation_replay_guard,
    )):
        raise MultiLeaseRuntimeError("completion_attestation_dependencies_required")
    if not 1 <= max_workers <= 3 or len(workers) != max_workers:
        raise MultiLeaseRuntimeError("exact_worker_count_required")
    if len({(w.get("owner"), w.get("run_id")) for w in workers}) != len(workers):
        raise MultiLeaseRuntimeError("worker_identity_reused")
    # The workflow attempt must come from trusted GitHub run metadata, never a default.
    if any(type(w.get("run_attempt")) is not int or w["run_attempt"] <= 0 for w in workers):
        raise MultiLeaseRuntimeError("worker_run_attempt_required")

    ref_sha, state = store.load()
    resolved: dict[str, tuple[str, list[str]]] = {}

    def validate_task(task):
        instruction, paths = resolve_claimed_instruction(
            task, catalog, expected_base_sha=expected_base_sha,
        )
        resolved[task["task_id"]] = (instruction, paths)
        return True

    try:
        claimed_state, leases = claim_batch(
            state, expected_revision=state["revision"], workers=workers,
            approval_verifier=approval_verifier, task_validator=validate_task,
            max_claims=max_workers, lease_seconds=lease_seconds, now=now,
        )
        store.commit(expected_ref_sha=ref_sha, new_state=claimed_state)
    except MultiLeaseStateConflict:
        raise MultiLeaseRuntimeError("claim_cas_conflict_no_workers_started") from None
    except Exception as exc:
        raise MultiLeaseRuntimeError("claim_rejected:" + type(exc).__name__) from None

    task_by_id = {task["task_id"]: task for task in claimed_state["tasks"]}
    output: dict[str, dict[str, Any]] = {}

    def execute(lease):
        task = dict(task_by_id[lease["task_id"]])
        instruction, paths = resolved[task["task_id"]]
        task["orca_lease"] = {
            "lease_id": lease["lease_id"], "owner": lease["owner"],
            "run_id": lease["run_id"], "run_attempt": lease["run_attempt"], "expires_at": lease["expires_at"],
            "run_nonce": lease["run_nonce"],
            "execution_attempt": lease["execution_attempt"],
        }
        worker = worker_factory(task, lease, instruction, paths)
        callback = getattr(worker, "run_claimed_task", None)
        if not callable(callback):
            raise MultiLeaseRuntimeError("worker_factory_returned_invalid_worker")
        receipt = callback(task=task, instruction=instruction, allowed_paths=paths)
        provisional = _provisional_result(task, receipt)
        if provisional is None:
            worker_result = receipt.get("result") if isinstance(receipt, dict) else None
            if (
                not isinstance(worker_result, dict)
                or worker_result.get("run_nonce") != lease.get("run_nonce")
            ):
                raise MultiLeaseRuntimeError("worker_result_lease_nonce_mismatch")
        result = provisional if provisional is not None else receipt_validator(task, receipt)
        return receipt, result

    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="orca-goal") as pool:
        futures = {pool.submit(execute, lease): lease for lease in leases}
        for future in as_completed(futures):
            lease = futures[future]
            task_id = lease["task_id"]
            try:
                receipt, result = future.result()
                provisional = _provisional_result(task_by_id[task_id] | {
                    "orca_lease": {
                        "lease_id": lease["lease_id"], "owner": lease["owner"],
                        "run_id": lease["run_id"], "run_attempt": lease["run_attempt"], "expires_at": lease["expires_at"],
                        "run_nonce": lease["run_nonce"],
                        "execution_attempt": lease["execution_attempt"],
                    }
                }, receipt)
                patch = _patch_envelope(receipt, resolved[task_id][1])
                if provisional is not None:
                    if patch is None:
                        raise MultiLeaseRuntimeError("provisional_patch_missing")
                    # Keep the lease active for a separately verified REA handoff.
                    # It expires under the queue's normal lease policy if no handoff occurs.
                    output[task_id] = {
                        "status": "PROVISIONAL_PENDING_REA",
                        "lease_id": lease["lease_id"],
                        **provisional,
                        **patch,
                        "rea_verification_required": True,
                        "execution_authorized": False,
                        "patch_authorized": False,
                        "merge_deploy_authorized": False,
                    }
                    continue
                task_for_verification = dict(task_by_id[task_id])
                task_for_verification["orca_lease"] = {
                    "lease_id": lease["lease_id"], "owner": lease["owner"],
                    "run_id": lease["run_id"], "expires_at": lease["expires_at"],
                    "run_nonce": lease["run_nonce"],
                    "execution_attempt": lease["execution_attempt"],
                }
                # The supervisor provider must return the exact signed envelope
                # produced outside the worker sandbox. The identity provider must
                # read REA, Recovery AI and task-bound approval from trusted stores.
                # Cryptographic verification and durable nonce consumption are
                # performed here, not delegated to a boolean callback.
                try:
                    from scripts.trusted_receipt_attestation import (
                        verify_trusted_receipt_attestation,
                    )
                    envelope_bytes = completion_attestation_envelope_provider(
                        task_for_verification, dict(lease), receipt,
                    )
                    expected = completion_attestation_identity_provider(
                        task_for_verification, dict(lease), receipt,
                    )
                    if not isinstance(expected, dict):
                        raise ValueError("trusted_expected_identity_missing")
                    expected = dict(expected)
                    # Queue/lease values override all caller-supplied identity claims.
                    expected.update({
                        "source_sha": task_for_verification.get("base_sha"),
                        "run_id": int(lease["run_id"]),
                        "run_attempt": lease["run_attempt"],
                        "task_id": task_id,
                        "lease_id": lease["lease_id"],
                        "owner": lease["owner"],
                        "run_nonce": lease["run_nonce"],
                    })
                    attested = verify_trusted_receipt_attestation(
                        envelope_bytes,
                        expected=expected,
                        signature_verifier=completion_attestation_signature_verifier,
                        replay_guard=completion_attestation_replay_guard,
                        now=now,
                    )
                except Exception:
                    raise MultiLeaseRuntimeError("completion_attestation_verification_failed") from None
                if not isinstance(attested, dict) or attested.get("status") != "VERIFIED":
                    raise MultiLeaseRuntimeError("completion_attestation_not_verified")
                if (
                    attested.get("task_id") != task_id
                    or attested.get("lease_id") != lease["lease_id"]
                    or attested.get("owner") != lease["owner"]
                    or attested.get("base_sha") != task_for_verification.get("base_sha")
                    or attested.get("run_id") != int(lease["run_id"])
                    or attested.get("run_attempt") != lease["run_attempt"]
                ):
                    raise MultiLeaseRuntimeError("completion_attestation_identity_mismatch")
                digest = _digest(receipt)
                _transition(store, lease, digest, success=True, now=now)
                output[task_id] = {
                    "status": "REVIEW_PENDING", "lease_id": lease["lease_id"],
                    "result_status": result["status"], "produced_sha": result["produced_sha"],
                    "evidence_sha256": digest,
                    **(patch or {}),
                }
            except Exception as exc:
                # Missing/invalid completion proof is not evidence of worker failure.
                # Persist quarantine and retain the exact lease to block expiry/reclaim.
                if isinstance(exc, MultiLeaseRuntimeError) and str(exc) in {
                    "completion_attestation_verification_failed",
                    "completion_attestation_not_verified",
                    "completion_attestation_identity_mismatch",
                    "worker_result_lease_nonce_mismatch",
                }:
                    try:
                        _quarantine(store, lease, str(exc), now=now)
                        output[task_id] = {
                            "status": "QUARANTINED", "lease_id": lease["lease_id"],
                            "attestation_error": str(exc),
                        }
                    except Exception as quarantine_exc:
                        output[task_id] = {
                            "status": "QUARANTINE_PERSISTENCE_FAILED",
                            "lease_id": lease["lease_id"],
                            "attestation_error": str(exc),
                            "persistence_failure": type(quarantine_exc).__name__,
                        }
                    continue
                # Other worker failures are deterministic and contain no raw model output.
                failure = _digest({
                    "lease_id": lease["lease_id"], "task_id": task_id,
                    "failure_type": type(exc).__name__,
                })
                try:
                    _transition(store, lease, failure, success=False, now=now)
                    output[task_id] = {
                        "status": "FAILED", "lease_id": lease["lease_id"],
                        "failure_type": type(exc).__name__,
                        "failure_reason_code": _safe_failure_reason_code(exc),
                    }
                except Exception as finalize_exc:
                    output[task_id] = {
                        "status": "QUARANTINED", "lease_id": lease["lease_id"],
                        "failure_type": type(exc).__name__,
                        "failure_reason_code": _safe_failure_reason_code(exc),
                        "finalization_failure": type(finalize_exc).__name__,
                        "finalization_failure_reason_code": _safe_failure_reason_code(finalize_exc),
                    }
    return {
        "status": "FINISHED_WITH_ISOLATED_RESULTS",
        "claimed": len(leases),
        "workers": output,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }

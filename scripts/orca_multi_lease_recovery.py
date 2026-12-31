"""Prepare a fresh, lineage-bound child task set from Recovery AI HOLD receipts.

This module never clears HOLD or authorizes execution. It only creates new task IDs
after the workflow's protected environment approval and requires the immutable
failed receipt to be present in the durable queue.
"""
from __future__ import annotations

import copy
import re
from typing import Any

PARENT_TASK_IDS = (
    "task-refill-read-json-test-20261102",
    "proposal-generator-unknown-goal-status-exclusion-regression-20261125",
    "queue-progress-rejects-whitespace-only-task-id-20261204",
)
SIGNED_TRIAL_TASK_IDS = (
    "agent-event-id-length-boundary-20261231",
    "agent-parent-task-id-length-boundary-20261231",
    "agent-role-length-boundary-20261231",
)
RECOVERABLE_PARENT_BATCHES = (PARENT_TASK_IDS, SIGNED_TRIAL_TASK_IDS)


class RecoveryReadmissionError(ValueError):
    """A Recovery AI child task cannot be safely prepared."""


def _failed_parent_evidence(state: dict[str, Any], parent_id: str) -> dict[str, Any]:
    tasks = [row for row in state.get("tasks", [])
             if isinstance(row, dict) and row.get("task_id") == parent_id]
    if len(tasks) != 1:
        raise RecoveryReadmissionError("recovery_parent_task_missing_or_ambiguous")
    parent = tasks[0]
    if (parent.get("status") != "failed" or parent.get("attempts", 0) < 1
            or parent.get("active_lease_id") is not None):
        raise RecoveryReadmissionError("recovery_parent_not_terminal_failed")
    receipts = [row for row in state.get("results", [])
                if isinstance(row, dict) and row.get("task_id") == parent_id]
    if len(receipts) != 1:
        raise RecoveryReadmissionError("recovery_parent_receipt_missing_or_ambiguous")
    receipt = receipts[0]
    hold = receipt.get("recovery_ai_hold")
    evidence = receipt.get("evidence_sha256")
    if (receipt.get("task_id") != parent_id
            or receipt.get("status") != "failed"
            or receipt.get("base_sha") != parent.get("base_sha")
            or receipt.get("attempt") != parent.get("attempts")
            or not isinstance(hold, dict)
            or hold.get("decision") != "HOLD"
            or hold.get("requires_human") is not True
            or hold.get("retry_authorized") is not False
            or hold.get("resume_authorized") is not False
            or hold.get("hold_clear_authorized") is not False
            or hold.get("execution_authorized") is not False
            or hold.get("patch_authorized") is not False
            or hold.get("merge_deploy_authorized") is not False
            or hold.get("fingerprint") != evidence
            or not isinstance(evidence, str) or not re.fullmatch(r"[0-9a-f]{64}", evidence)
            or not isinstance(receipt.get("lease_id"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", receipt["lease_id"])):
        raise RecoveryReadmissionError("recovery_ai_hold_evidence_invalid")
    return receipt


def build_recovery_readback(*, state: dict[str, Any], queue_ref_sha: str,
                            repository: str,
                            parent_task_ids: tuple[str, ...] | list[str] | None = None
                            ) -> tuple[dict[str, Any], dict[str, Any]]:
    """Generate a Recovery AI artifact from durable receipts and validate readback."""
    from scripts.orca_multi_lease_goal_runtime_adapter import build_receipt_evidence
    from scripts.orca_recovery_evidence_bridge import build_recovery_hold
    from scripts.orca_multi_lease_queue import validate_state
    try:
        validate_state(state)
    except Exception:
        raise RecoveryReadmissionError("recovery_queue_snapshot_invalid") from None
    if not isinstance(queue_ref_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", queue_ref_sha):
        raise RecoveryReadmissionError("recovery_queue_ref_sha_invalid")
    if parent_task_ids is None:
        candidates = []
        for batch in RECOVERABLE_PARENT_BATCHES:
            try:
                candidate = [_failed_parent_evidence(state, parent_id) for parent_id in batch]
            except RecoveryReadmissionError:
                continue
            source_identity = {
                (row.get("source_repository"), row.get("source_run_id"),
                 row.get("source_run_attempt"), row.get("source_workflow"),
                 row.get("base_sha"))
                for row in candidate
            }
            if len(source_identity) == 1:
                candidates.append((batch, candidate))
        if len(candidates) != 1:
            reason = "recovery_parent_batch_not_unique" if candidates else "recovery_parent_batch_not_complete"
            raise RecoveryReadmissionError(reason)
        parent_task_ids, receipts = candidates[0]
    else:
        if (not isinstance(parent_task_ids, (tuple, list))
                or len(parent_task_ids) != 3
                or any(not isinstance(item, str) or not item for item in parent_task_ids)
                or len(set(parent_task_ids)) != 3
                or tuple(parent_task_ids) not in RECOVERABLE_PARENT_BATCHES):
            raise RecoveryReadmissionError("recovery_parent_batch_not_allowlisted")
        receipts = [_failed_parent_evidence(state, parent_id) for parent_id in parent_task_ids]
    first = receipts[0]
    source_repository, source_run_id = first.get("source_repository"), first.get("source_run_id")
    source_run_attempt, source_workflow = first.get("source_run_attempt"), first.get("source_workflow")
    source_sha = first.get("base_sha")
    if source_repository != repository:
        raise RecoveryReadmissionError("recovery_source_repository_mismatch")
    if (not isinstance(source_run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", source_run_id)
            or type(source_run_attempt) is not int or source_run_attempt < 1
            or source_workflow not in {
                ".github/workflows/distributed-autonomous-loop.yml",
                ".github/workflows/orca-three-worker-goal-runtime.yml",
            }
            or not isinstance(source_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", source_sha)):
        raise RecoveryReadmissionError("recovery_source_provenance_invalid")
    for receipt in receipts:
        if any(receipt.get(key) != expected for key, expected in (
            ("source_repository", source_repository), ("source_run_id", source_run_id),
            ("source_run_attempt", source_run_attempt), ("source_workflow", source_workflow),
            ("base_sha", source_sha),
        )):
            raise RecoveryReadmissionError("recovery_parent_source_runs_mismatch")
    try:
        evidence = build_receipt_evidence(
            repository=source_repository, run_id=source_run_id,
            run_attempt=source_run_attempt, base_sha=source_sha,
            queue_branch="orca-state", queue_path="state/multi-lease-queue.json",
            queue_ref_sha=queue_ref_sha, queue_revision=state["revision"],
            receipts=receipts, source_workflow=source_workflow,
            expected_task_ids=list(parent_task_ids))
        hold = build_recovery_hold(
            evidence, repository=source_repository, run_id=source_run_id,
            run_attempt=source_run_attempt, source_sha=source_sha, queue_state=state)
    except Exception:
        raise RecoveryReadmissionError("recovery_evidence_generation_failed") from None
    if (hold.get("status") != "REVIEW_REQUIRED" or hold.get("requires_human") is not True
            or any(hold.get(key) is not False for key in (
                "retry_authorized", "hold_clear_authorized", "execution_authorized",
                "patch_authorized", "merge_deploy_authorized"))
            or not isinstance(hold.get("evidence_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", hold["evidence_sha256"])):
        raise RecoveryReadmissionError("recovery_evidence_readback_not_held")
    return evidence, hold


def verify_recovery_hold_readback(*, evidence: dict[str, Any], hold: dict[str, Any],
                                  state: dict[str, Any]) -> bool:
    """Recompute the Recovery AI decision against the authoritative queue snapshot."""
    from scripts.orca_recovery_evidence_bridge import build_recovery_hold
    source = evidence.get("source") if isinstance(evidence, dict) else None
    if not isinstance(source, dict) or not isinstance(hold, dict):
        raise RecoveryReadmissionError("recovery_readback_shape_invalid")
    try:
        expected = build_recovery_hold(
            evidence, repository=source["repository"], run_id=source["run_id"],
            run_attempt=source["run_attempt"], source_sha=source["base_sha"],
            queue_state=state)
    except Exception:
        raise RecoveryReadmissionError("recovery_readback_verification_failed") from None
    if hold != expected:
        raise RecoveryReadmissionError("recovery_readback_digest_or_content_mismatch")
    return True


def build_recovery_child_catalog(
    *, state: dict[str, Any], catalog: dict[str, Any], run_id: str, run_attempt: int,
    recovery_hold: dict[str, Any], max_children: int = len(PARENT_TASK_IDS),
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Create fresh child IDs only from read-back-verified Recovery AI HOLD evidence."""
    if type(max_children) is not int or not 1 <= max_children <= len(PARENT_TASK_IDS):
        raise RecoveryReadmissionError("recovery_child_count_invalid")
    if (not isinstance(recovery_hold, dict) or recovery_hold.get("mode") != "READ_ONLY"
            or recovery_hold.get("status") != "REVIEW_REQUIRED"
            or recovery_hold.get("requires_human") is not True
            or any(recovery_hold.get(key) is not False for key in (
                "retry_authorized", "resume_authorized", "hold_clear_authorized",
                "execution_authorized", "patch_authorized", "merge_deploy_authorized"))):
        raise RecoveryReadmissionError("recovery_hold_not_verified_for_readmission")
    hold_rows = recovery_hold.get("failed_receipts")
    if not isinstance(hold_rows, list):
        raise RecoveryReadmissionError("recovery_hold_receipts_missing")
    hold_by_task = {row.get("task_id"): row for row in hold_rows if isinstance(row, dict)}
    evidence_digest = recovery_hold.get("evidence_sha256")
    queue_pointer = recovery_hold.get("queue")
    if (not isinstance(evidence_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", evidence_digest)
            or not isinstance(queue_pointer, dict)
            or not isinstance(queue_pointer.get("ref_sha"), str)
            or not re.fullmatch(r"[0-9a-f]{40}", queue_pointer["ref_sha"])
            or type(queue_pointer.get("revision")) is not int
            or queue_pointer.get("revision") != state.get("revision")):
        raise RecoveryReadmissionError("recovery_hold_provenance_invalid")
    if (not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
            or type(run_attempt) is not int or not 1 <= run_attempt <= 9999):
        raise RecoveryReadmissionError("recovery_run_identity_invalid")
    if (not isinstance(state, dict) or state.get("global_hold") is not False
            or state.get("emergency_stop") is not False):
        raise RecoveryReadmissionError("recovery_queue_safety_hold_active")
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise RecoveryReadmissionError("recovery_catalog_invalid")

    entries = {}
    for row in catalog["tasks"]:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            if row["id"] in entries:
                raise RecoveryReadmissionError("recovery_catalog_parent_ambiguous")
            entries[row["id"]] = row

    updated = copy.deepcopy(catalog)
    children = []
    parent_task_ids = [row.get("task_id") for row in hold_rows if isinstance(row, dict)]
    if (len(hold_rows) != 3 or len(parent_task_ids) != 3
            or len(set(parent_task_ids)) != 3
            or tuple(parent_task_ids) not in RECOVERABLE_PARENT_BATCHES):
        raise RecoveryReadmissionError("recovery_hold_requires_exact_allowlisted_three_parent_batch")
    for parent_id in parent_task_ids[:max_children]:
        parent_entry = entries.get(parent_id)
        if not isinstance(parent_entry, dict) or parent_entry.get("execution_approved") is not True:
            raise RecoveryReadmissionError("recovery_parent_catalog_not_approved")
        receipt = _failed_parent_evidence(state, parent_id)
        held_receipt = hold_by_task.get(parent_id)
        if (not isinstance(held_receipt, dict)
                or held_receipt.get("lease_id") != receipt.get("lease_id")
                or held_receipt.get("evidence_sha256") != receipt.get("evidence_sha256")
                or held_receipt.get("status") != "failed"):
            raise RecoveryReadmissionError("recovery_hold_parent_receipt_mismatch")
        child_id = f"{parent_id}-r{run_id}a{run_attempt}"
        if child_id in entries:
            raise RecoveryReadmissionError("recovery_child_catalog_id_already_exists")
        if any(isinstance(row, dict) and row.get("task_id") == child_id
               for row in state.get("tasks", [])):
            raise RecoveryReadmissionError("recovery_child_task_id_already_exists")
        child = copy.deepcopy(parent_entry)
        child["instruction"] = (
            child["instruction"].rstrip()
            + "\n\nRecovery lineage (verified evidence; not execution permission): "
            + f"parent_task_id={parent_id}; source_lease_id={receipt['lease_id']}; "
            + f"source_failure_evidence_sha256={receipt['evidence_sha256']}; "
            + f"recovery_decision_fingerprint={receipt['recovery_ai_hold']['fingerprint']}; "
            + f"recovery_hold_evidence_sha256={evidence_digest}; "
            + f"source_queue_revision={queue_pointer['revision']}; "
            + f"source_queue_ref_sha={queue_pointer['ref_sha']}"
        )
        child.update({
            "id": child_id,
            "recovery_parent_task_id": parent_id,
            "recovery_source_lease_id": receipt["lease_id"],
            "recovery_source_evidence_sha256": receipt["evidence_sha256"],
            "recovery_decision_fingerprint": receipt["recovery_ai_hold"]["fingerprint"],
            "recovery_evidence_sha256": evidence_digest,
            "recovery_queue_revision": queue_pointer["revision"],
            "recovery_queue_ref_sha": queue_pointer["ref_sha"],
            "recovery_requires_human_approval": True,
        })
        updated["tasks"].append(child)
        children.append({
            "task_id": child_id,
            "parent_task_id": parent_id,
            "source_lease_id": receipt["lease_id"],
            "source_evidence_sha256": receipt["evidence_sha256"],
            "recovery_evidence_sha256": evidence_digest,
        })
    return updated, children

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


def build_recovery_child_catalog(
    *, state: dict[str, Any], catalog: dict[str, Any], run_id: str, run_attempt: int,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Create three fresh catalog entries bound to immutable Recovery AI HOLD receipts."""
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
    for parent_id in PARENT_TASK_IDS:
        parent_entry = entries.get(parent_id)
        if not isinstance(parent_entry, dict) or parent_entry.get("execution_approved") is not True:
            raise RecoveryReadmissionError("recovery_parent_catalog_not_approved")
        receipt = _failed_parent_evidence(state, parent_id)
        child_id = f"{parent_id}-r{run_id}a{run_attempt}"
        if child_id in entries:
            raise RecoveryReadmissionError("recovery_child_catalog_id_already_exists")
        if any(isinstance(row, dict) and row.get("task_id") == child_id
               for row in state.get("tasks", [])):
            raise RecoveryReadmissionError("recovery_child_task_id_already_exists")
        child = copy.deepcopy(parent_entry)
        child.update({
            "id": child_id,
            "recovery_parent_task_id": parent_id,
            "recovery_source_lease_id": receipt["lease_id"],
            "recovery_source_evidence_sha256": receipt["evidence_sha256"],
            "recovery_decision_fingerprint": receipt["recovery_ai_hold"]["fingerprint"],
            "recovery_requires_human_approval": True,
        })
        updated["tasks"].append(child)
        children.append({
            "task_id": child_id,
            "parent_task_id": parent_id,
            "source_lease_id": receipt["lease_id"],
            "source_evidence_sha256": receipt["evidence_sha256"],
        })
    return updated, children

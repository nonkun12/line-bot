"""Durable append-only receipts for isolated ORCA repair-child execution.

The AUTHORIZED event is committed atomically with one-time permit consumption.
A terminal RESULT event is committed separately after the sandbox exits. A
crash leaves an AUTHORIZED-only record and is deliberately not auto-replayed.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any

_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")
_FALSE_FLAGS = (
    "retry_authorized", "resume_authorized", "hold_clear_authorized",
    "patch_authorized", "merge_deploy_authorized",
)


class RepairChildReceiptError(RuntimeError):
    """A durable repair-child receipt could not be safely written or verified."""


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _utc(now: datetime | None = None) -> str:
    value = now or datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise RepairChildReceiptError("repair_child_receipt_clock_invalid")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def build_authorized_receipt(authorization: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    required = (
        "approval_id", "nonce", "parent_task_id", "child_task_id", "base_sha",
        "queue_ref_sha", "queue_revision", "source_evidence_sha256",
        "recovery_evidence_sha256", "repair_patch_sha256", "allowed_paths",
    )
    if not isinstance(authorization, dict) or any(k not in authorization for k in required):
        raise RepairChildReceiptError("repair_child_receipt_authorization_invalid")
    if (not _SHA40.fullmatch(str(authorization["base_sha"]))
            or not _SHA40.fullmatch(str(authorization["queue_ref_sha"]))
            or any(not _SHA64.fullmatch(str(authorization[k])) for k in (
                "source_evidence_sha256", "recovery_evidence_sha256", "repair_patch_sha256"))
            or type(authorization["queue_revision"]) is not int
            or not isinstance(authorization["allowed_paths"], list)
            or len(authorization["allowed_paths"]) != 1
            or not authorization["allowed_paths"][0].startswith("tests/")):
        raise RepairChildReceiptError("repair_child_receipt_authorization_invalid")
    return {
        "event": "AUTHORIZED",
        "approval_id": authorization["approval_id"],
        "nonce": authorization["nonce"],
        "parent_task_id": authorization["parent_task_id"],
        "child_task_id": authorization["child_task_id"],
        "base_sha": authorization["base_sha"],
        "queue_ref_sha": authorization["queue_ref_sha"],
        "queue_revision": authorization["queue_revision"],
        "source_evidence_sha256": authorization["source_evidence_sha256"],
        "recovery_evidence_sha256": authorization["recovery_evidence_sha256"],
        "repair_patch_sha256": authorization["repair_patch_sha256"],
        "test_path": authorization["allowed_paths"][0],
        "created_at": _utc(now),
        **{key: False for key in _FALSE_FLAGS},
    }


def append_authorized_receipt(state: dict[str, Any], authorization: dict[str, Any],
                              *, now: datetime | None = None) -> dict[str, Any]:
    records = state.get("repair_child_receipts", [])
    if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
        raise RepairChildReceiptError("repair_child_receipt_state_invalid")
    receipt = build_authorized_receipt(authorization, now=now)
    if any(row.get("approval_id") == receipt["approval_id"]
           or row.get("nonce") == receipt["nonce"] for row in records):
        raise RepairChildReceiptError("repair_child_receipt_replay")
    updated = dict(state)
    updated["repair_child_receipts"] = [*records, receipt]
    return updated


def persist_repair_child_result(*, store: Any, authorization: dict[str, Any],
                                consumption: dict[str, Any], execution: dict[str, Any],
                                now: datetime | None = None) -> dict[str, Any]:
    """Append a terminal receipt with GitHub Contents API ref/blob CAS and readback."""
    if (not isinstance(consumption, dict) or consumption.get("status") != "CONSUMED"
            or consumption.get("approval_id") != authorization.get("approval_id")
            or consumption.get("child_task_id") != authorization.get("child_task_id")
            or consumption.get("execution_authorized") is not True
            or any(consumption.get(key) is not False for key in _FALSE_FLAGS)):
        raise RepairChildReceiptError("repair_child_receipt_consumption_invalid")
    if not isinstance(execution, dict) or execution.get("child_task_id") != authorization.get("child_task_id"):
        raise RepairChildReceiptError("repair_child_receipt_execution_invalid")
    status = execution.get("status")
    if status not in {"SUCCEEDED", "FAILED"}:
        raise RepairChildReceiptError("repair_child_receipt_status_invalid")
    changed = execution.get("changed_paths")
    test_path = authorization.get("allowed_paths", [None])[0]
    if changed != [test_path] or execution.get("test_path") != test_path:
        raise RepairChildReceiptError("repair_child_receipt_scope_invalid")
    returncode = execution.get("returncode")
    elapsed = execution.get("elapsed_seconds")
    timeout = execution.get("timeout_seconds")
    if (type(returncode) is not int or returncode < 0
            or (status == "SUCCEEDED") != (returncode == 0)):
        raise RepairChildReceiptError("repair_child_receipt_exit_code_invalid")
    if (not isinstance(elapsed, (int, float)) or isinstance(elapsed, bool)
            or elapsed < 0 or type(timeout) is not int or not 1 <= timeout <= 180
            or execution.get("cpu_limit_seconds") != 180
            or execution.get("memory_limit_bytes") != 4294967296):
        raise RepairChildReceiptError("repair_child_receipt_resource_evidence_invalid")
    if execution.get("patch_sha256") != authorization.get("repair_patch_sha256"):
        raise RepairChildReceiptError("repair_child_receipt_patch_mismatch")
    if any(execution.get(key) is not False for key in (
        "parent_hold_mutated", *_FALSE_FLAGS)):
        raise RepairChildReceiptError("repair_child_receipt_authority_escalation")
    stdout = execution.get("stdout", "")
    stderr = execution.get("stderr", "")
    if not isinstance(stdout, str) or not isinstance(stderr, str):
        raise RepairChildReceiptError("repair_child_receipt_output_invalid")
    result = {
        "event": "RESULT",
        "approval_id": authorization["approval_id"],
        "nonce": authorization["nonce"],
        "parent_task_id": authorization["parent_task_id"],
        "child_task_id": authorization["child_task_id"],
        "status": status,
        "returncode": execution["returncode"],
        "test_path": test_path,
        "patch_sha256": authorization["repair_patch_sha256"],
        "changed_paths": changed,
        "stdout_sha256": hashlib.sha256(stdout.encode("utf-8")).hexdigest(),
        "stderr_sha256": hashlib.sha256(stderr.encode("utf-8")).hexdigest(),
        "elapsed_seconds": execution.get("elapsed_seconds"),
        "timeout_seconds": execution.get("timeout_seconds"),
        "cpu_limit_seconds": execution.get("cpu_limit_seconds"),
        "memory_limit_bytes": execution.get("memory_limit_bytes"),
        "finished_at": _utc(now),
        **{key: False for key in _FALSE_FLAGS},
        "parent_hold_mutated": False,
    }
    result["result_sha256"] = hashlib.sha256(_canonical(result)).hexdigest()
    try:
        ref_sha, state = store.load()
        records = state.get("repair_child_receipts", [])
        auth_rows = [r for r in records if isinstance(r, dict)
                     and r.get("event") == "AUTHORIZED"
                     and r.get("approval_id") == authorization["approval_id"]
                     and r.get("nonce") == authorization["nonce"]]
        result_rows = [r for r in records if isinstance(r, dict)
                       and r.get("event") == "RESULT"
                       and r.get("approval_id") == authorization["approval_id"]]
        if len(auth_rows) != 1 or result_rows:
            raise RepairChildReceiptError("repair_child_receipt_authorized_record_missing_or_duplicate")
        from scripts.orca_multi_lease_recovery import _failed_parent_evidence
        parent = _failed_parent_evidence(state, authorization["parent_task_id"])
        if (parent.get("evidence_sha256") != authorization["source_evidence_sha256"]
                or parent.get("base_sha") != authorization["base_sha"]):
            raise RepairChildReceiptError("repair_child_receipt_parent_evidence_changed")
        updated = dict(state)
        updated["repair_child_receipts"] = [*records, result]
        updated["revision"] = state["revision"] + 1
        commit_sha = store.commit(expected_ref_sha=ref_sha, new_state=updated)
        readback_ref, readback = store.load()
    except RepairChildReceiptError:
        raise
    except Exception:
        raise RepairChildReceiptError("repair_child_receipt_cas_failed") from None
    rows = readback.get("repair_child_receipts") if isinstance(readback, dict) else None
    if (not isinstance(commit_sha, str) or not _SHA40.fullmatch(commit_sha)
            or readback_ref != commit_sha or readback.get("revision") != state["revision"] + 1
            or not isinstance(rows, list) or rows.count(result) != 1
            or sum(1 for row in rows if isinstance(row, dict)
                   and row.get("event") == "RESULT"
                   and row.get("approval_id") == authorization["approval_id"]) != 1):
        raise RepairChildReceiptError("repair_child_receipt_readback_failed")
    return {"status": "PERSISTED", "receipt": result, "commit_sha": commit_sha}

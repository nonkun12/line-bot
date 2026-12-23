"""Persist an orchestration-level Recovery AI HOLD after a claimed child batch aborts.

This records only the parent's inability to verify all child evidence. It does
not fabricate a worker result/receipt and never authorizes retry or execution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from scripts.recovery_ai import RecoveryStore
from scripts.orca_multi_lease_queue import validate_state

_SHA = re.compile(r"^[0-9a-f]{40}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_RUN_ID = re.compile(r"^[1-9][0-9]{0,19}$")
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_REASON = re.compile(r"^[a-z0-9_:-]{1,120}$")
_OWNER = "github-actions:orca-independent-worker"


class DispatchFailureHoldError(ValueError):
    """Raised when the parent dispatch failure manifest is not trustworthy."""


def _load(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise DispatchFailureHoldError("dispatch_failure_manifest_unreadable") from None
    if not isinstance(value, dict):
        raise DispatchFailureHoldError("dispatch_failure_manifest_invalid")
    return value


def persist_dispatch_failure_hold(
    manifest_path: Path, durable_state_path: Path, queue_state_path: Path,
) -> dict[str, Any]:
    manifest = _load(manifest_path)
    slots = manifest.get("leases_by_slot")
    parent_id = manifest.get("parent_run_id")
    attempt = manifest.get("parent_run_attempt")
    parent_sha = manifest.get("parent_sha")
    reason = manifest.get("reason_code")
    correlation = manifest.get("correlation_id")
    if (
        manifest.get("schema_version") != 1
        or not isinstance(correlation, str)
        or not re.fullmatch(r"[0-9a-f]{32}", correlation)
        or not isinstance(parent_id, str) or not _RUN_ID.fullmatch(parent_id)
        or type(attempt) is not int or attempt < 1
        or not isinstance(parent_sha, str) or not _SHA.fullmatch(parent_sha)
        or not isinstance(reason, str) or not _REASON.fullmatch(reason)
        or not isinstance(slots, dict) or set(slots) != {"1", "2", "3"}
    ):
        raise DispatchFailureHoldError("dispatch_failure_manifest_identity_invalid")

    task_ids: set[str] = set()
    child_run_ids: set[str] = set()
    leases: list[dict[str, Any]] = []
    for slot in ("1", "2", "3"):
        lease = slots[slot]
        if not isinstance(lease, dict):
            raise DispatchFailureHoldError("dispatch_failure_lease_invalid")
        task_id, run_id = lease.get("task_id"), lease.get("run_id")
        lease_id, base_sha = lease.get("lease_id"), lease.get("base_sha")
        if (
            not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id)
            or not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id)
            or run_id == parent_id
            or not isinstance(lease_id, str) or not _DIGEST.fullmatch(lease_id)
            or base_sha != parent_sha
            or lease.get("owner") != _OWNER
        ):
            raise DispatchFailureHoldError("dispatch_failure_lease_binding_invalid")
        task_ids.add(task_id)
        child_run_ids.add(run_id)
        leases.append(lease)
    if len(task_ids) != 3 or len(child_run_ids) != 3:
        raise DispatchFailureHoldError("dispatch_failure_worker_identity_reused")

    try:
        queue_state = json.loads(queue_state_path.read_text(encoding="utf-8"))
        validate_state(queue_state)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise DispatchFailureHoldError("durable_orca_queue_unreadable_or_invalid") from None

    # The journal is written before the CAS so that a lost API response can be
    # recovered. Never treat that intent as proof: verify every exact lease
    # against the current durable queue snapshot before persisting a HOLD.
    task_by_id = {row["task_id"]: row for row in queue_state["tasks"]}
    for lease in leases:
        task = task_by_id.get(lease["task_id"])
        stored = queue_state["leases"].get(lease["lease_id"])
        if (
            isinstance(task, dict)
            and task.get("status") == "leased"
            and task.get("active_lease_id") == lease["lease_id"]
            and stored == lease
        ):
            continue
        # The dispatcher can time out after the 40-minute lease expires.
        # Accept only the queue's immutable expiry record for this exact lease;
        # it is not a worker receipt and cannot authorize retry.
        expired = [
            row for row in queue_state["results"]
            if isinstance(row, dict) and row.get("lease_id") == lease["lease_id"]
        ]
        expected_digest = hashlib.sha256(
            ("expired:" + lease["lease_id"]).encode("utf-8")
        ).hexdigest()
        if (
            not isinstance(task, dict)
            or task.get("status") != "failed"
            or task.get("active_lease_id") is not None
            or len(expired) != 1
            or expired[0].get("task_id") != lease["task_id"]
            or expired[0].get("run_id") != lease["run_id"]
            or expired[0].get("owner") != lease["owner"]
            or expired[0].get("base_sha") != lease["base_sha"]
            or expired[0].get("status") != "expired"
            or expired[0].get("evidence_sha256") != expected_digest
        ):
            raise DispatchFailureHoldError("claimed_lease_not_present_in_durable_queue")

    try:
        durable = json.loads(durable_state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise DispatchFailureHoldError("durable_recovery_state_unreadable") from None
    if not isinstance(durable, dict):
        raise DispatchFailureHoldError("durable_recovery_state_invalid")
    recovery = durable.get("recovery_ai")
    if (
        not isinstance(recovery, dict) or recovery.get("schema_version") != 1
        or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery
    ):
        raise DispatchFailureHoldError("durable_recovery_snapshot_invalid")

    local_path = durable_state_path.with_name(durable_state_path.name + ".dispatch-recovery")
    local_path.write_text(
        json.dumps(recovery, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    store = RecoveryStore(local_path)
    reason_digest = hashlib.sha256(reason.encode("utf-8")).hexdigest()
    decisions = []
    try:
        for lease in leases:
            decision = store.record_failure(
                lease["task_id"], "unknown", [reason],
                failure_provenance={
                    "source_run_id": int(parent_id),
                    "source_run_attempt": attempt,
                    "result_status": "BLOCKED",
                    "exit_code": 80,
                    "failure_reason_sha256": reason_digest,
                    "base_sha": lease["base_sha"],
                    "produced_sha": parent_sha,
                },
            )
            if decision.action != "HOLD" or decision.requires_human is not True:
                raise DispatchFailureHoldError("dispatch_failure_did_not_produce_human_hold")
            decisions.append({
                "task_id": lease["task_id"],
                "action": decision.action,
                "reason": decision.reason,
                "fingerprint": decision.fingerprint,
                "source_child_run_id": lease["run_id"],
                "lease_id": lease["lease_id"],
            })
        updated_recovery = json.loads(local_path.read_text(encoding="utf-8"))
        durable["recovery_ai"] = updated_recovery
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", dir=durable_state_path.parent, delete=False,
            ) as handle:
                temp_name = handle.name
                json.dump(durable, handle, ensure_ascii=False, sort_keys=True, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, durable_state_path)
            temp_name = None
            directory_fd = os.open(durable_state_path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError as exc:
            raise DispatchFailureHoldError("durable_recovery_state_atomic_write_failed") from exc
        finally:
            if temp_name:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
    finally:
        try:
            local_path.unlink()
        except OSError:
            pass

    return {
        "status": "ORCHESTRATION_FAILURE_HOLD_PERSISTED",
        "parent_run_id": parent_id,
        "parent_run_attempt": attempt,
        "correlation_id": correlation,
        "held_task_ids": sorted(task_ids),
        "decisions": decisions,
        "worker_failure_receipts_fabricated": False,
        "retry_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--durable-state", type=Path, required=True)
    parser.add_argument("--queue-state", type=Path, required=True)
    args = parser.parse_args()
    result = persist_dispatch_failure_hold(args.manifest, args.durable_state, args.queue_state)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

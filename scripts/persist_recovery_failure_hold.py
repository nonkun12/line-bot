"""Persist verified Recovery AI failure evidence after a failed task run.

This is deliberately narrower than the normal candidate-bearing state exporter:
it merges exact HOLD or retryable failure records only when the matching Orca
receipt and task-bound execution, REA, and Control Tower evidence are verified.
It cannot clear a hold, authorize execution, or copy arbitrary run-local state.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.loop_failure_codes import failure_code_category, is_safe_failure_code

_SHA = re.compile(r"[0-9a-f]{40}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_FINGERPRINT = re.compile(r"[0-9a-f]{64}")
_TASK_ID = re.compile(r"[A-Za-z0-9._-]{1,100}")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON input: {path.name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"JSON root must be an object: {path.name}")
    return value


def _validated_failures(
    results_path: Path, recovery: dict[str, Any], orca_queue: dict[str, Any] | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    lines = [line for line in results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines or len(lines) > 4:
        raise ValueError("failure HOLD persistence requires 1–4 task results")
    rows: list[dict[str, Any]] = []
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("task result JSON is invalid") from exc
        if not isinstance(row, dict) or row.get("status") not in {"FAIL", "TIMEOUT"}:
            raise ValueError("every task result must be an exact FAIL or TIMEOUT record")
        rows.append(row)
    task_ids = [row.get("task_id") for row in rows]
    if len(task_ids) != len(set(task_ids)):
        raise ValueError("duplicate task IDs are not allowed in a failure batch")
    validated: list[tuple[str, dict[str, Any]]] = []
    for row in rows:
        task_id = row.get("task_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task ID is invalid")
        if type(row.get("exit_code")) is not int or row["exit_code"] == 0:
            raise ValueError("failed task exit code is missing")
        if not isinstance(row.get("failure_reason"), str) or not row["failure_reason"]:
            raise ValueError("failure reason is missing")
        failure_code = row.get("failure_code")
        if failure_code is not None and not is_safe_failure_code(failure_code):
            raise ValueError("failure code is not allowlisted")
        if not isinstance(row.get("base_sha"), str) or not _SHA.fullmatch(row["base_sha"]):
            raise ValueError("base SHA is invalid")
        if not isinstance(row.get("produced_sha"), str) or not _SHA.fullmatch(row["produced_sha"]):
            raise ValueError("produced SHA is invalid")
        if not isinstance(row.get("run_nonce"), str) or not _NONCE.fullmatch(row["run_nonce"]):
            raise ValueError("run nonce is invalid")

        approval = row.get("execution_approval")
        if not isinstance(approval, dict) or approval.get("gate") != "PASS" or approval.get("execution_authorized") is not True:
            raise ValueError("failed task execution approval evidence is missing")
        if approval.get("task_id") != task_id or approval.get("base_sha") != row["base_sha"]:
            raise ValueError("execution approval identity mismatch")

        rea = row.get("rea")
        if (
            not isinstance(rea, dict) or rea.get("gate") != "PASS"
            or rea.get("mode") != "OBSERVE_ONLY" or rea.get("target_sha") != row["base_sha"]
            or any(rea.get(key) is not False for key in (
                "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
            ))
        ):
            raise ValueError("read-only REA evidence is missing or unsafe")

        control = row.get("control_tower")
        orchestration = control.get("orchestration") if isinstance(control, dict) else None
        if (
            not isinstance(control, dict) or control.get("recorded") is not True
            or not isinstance(orchestration, dict)
            or orchestration.get("allow_continue") is not False
            or orchestration.get("task_id") != task_id
            or orchestration.get("repair_executed") is not False
        ):
            raise ValueError("Control Tower failure evidence is missing or unsafe")

        recovery_result = row.get("recovery_ai")
        decision = recovery_result.get("decision") if isinstance(recovery_result, dict) else None
        if (
            not isinstance(recovery_result, dict) or recovery_result.get("recorded") is not True
            or recovery_result.get("status") != row.get("status") or not isinstance(decision, dict)
            or decision.get("action") not in {"HOLD", "RETRY", "REPAIR_ONCE"}
            or decision.get("task_id") != task_id
            or type(decision.get("requires_human")) is not bool
            or decision.get("requires_human") != (decision.get("action") == "HOLD")
            or not isinstance(decision.get("fingerprint"), str)
            or not _FINGERPRINT.fullmatch(decision["fingerprint"])
            or type(decision.get("consecutive_failures")) is not int
            or decision["consecutive_failures"] < 1
        ):
            raise ValueError("Recovery AI failure decision evidence is missing")
        expected_control = {
            "HOLD": ("HOLD", "HOLD_FOR_REVIEW"),
            "RETRY": ("RECOVER", "SCHEDULE_BOUNDED_RETRY"),
            "REPAIR_ONCE": ("DIAGNOSE", "PREPARE_BOUNDED_REPAIR_REVIEW"),
        }[decision["action"]]
        if (orchestration.get("phase"), orchestration.get("next_action")) != expected_control:
            raise ValueError("Control Tower phase does not match Recovery AI action")
        if decision["action"] == "RETRY" and orchestration.get("retry_executed") is not False:
            raise ValueError("Control Tower retry evidence must remain non-executing")

        if recovery.get("schema_version") != 1 or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery:
            raise ValueError("local Recovery AI state schema is invalid")
        record = recovery["tasks"].get(task_id)
        if not isinstance(record, dict):
            raise ValueError("local Recovery AI HOLD does not match exact task result")
        stored_failure_code = record.get("last_failure_code")
        if failure_code is None:
            # A genuinely unclassified failure may be persisted only as an explicit
            # unknown-category HOLD, with no failure code on either side. This keeps
            # unknown runtime errors fail-closed without inventing a diagnosis.
            failure_code_matches = (
                "last_failure_code" not in record
                and record.get("last_category") == "unknown"
            )
        elif "last_failure_code" in record:
            failure_code_matches = stored_failure_code == failure_code
        else:
            # Legacy records may omit the code only when their stored category
            # agrees with the canonical category of the result's safe code.
            failure_code_matches = record.get("last_category") == failure_code_category(failure_code)
        expected_held = decision.get("action") == "HOLD"
        if (
            record.get("held") is not expected_held
            or record.get("last_decision_action") != decision.get("action")
            or record.get("last_decision_reason") != decision.get("reason")
            or record.get("last_fingerprint") != decision.get("fingerprint")
            or not failure_code_matches
            or record.get("consecutive_failures") != decision.get("consecutive_failures")
            or (expected_held and record.get("hold_reason") != decision.get("reason"))
            or not isinstance(record.get("fingerprints"), list)
            or not record["fingerprints"]
            or record["fingerprints"][-1] != decision.get("fingerprint")
        ):
            raise ValueError("local Recovery AI failure does not match exact task result")
        incoming_record = dict(record)
        lease_binding = row.get("orca_lease")
        lease_id = lease_binding.get("lease_id") if isinstance(lease_binding, dict) else None
        run_id = lease_binding.get("run_id") if isinstance(lease_binding, dict) else None
        receipts = [
            receipt for receipt in (orca_queue or {}).get("results", [])
            if isinstance(receipt, dict)
            and receipt.get("task_id") == task_id
            and receipt.get("status") == "failed"
            and receipt.get("lease_id") == lease_id
            and receipt.get("run_id") == run_id
            and receipt.get("base_sha") == row["base_sha"]
        ]
        worker_receipt = row.get("worker_receipt")
        receipt_digest_matches = False
        if isinstance(worker_receipt, dict):
            canonical_receipt = json.dumps(
                worker_receipt, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            receipt_digest_matches = (
                len(receipts) == 1
                and hashlib.sha256(canonical_receipt).hexdigest()
                == receipts[0].get("evidence_sha256")
            )
        receipt_bound = (
            isinstance(lease_id, str) and re.fullmatch(r"[0-9a-f]{64}", lease_id)
            and isinstance(run_id, str) and run_id.strip()
            and len(receipts) == 1
            and isinstance(receipts[0].get("evidence_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", receipts[0]["evidence_sha256"])
        )
        # Non-Orca legacy Loop failures may persist a safety HOLD without a
        # lease receipt. They must never become retryable: retry authorization
        # still requires the exact Orca-bound source evidence below.
        unleased_hold = lease_binding is None and decision.get("action") == "HOLD"
        if row.get("status") == "TIMEOUT" and not receipt_bound:
            raise ValueError("TIMEOUT persistence requires a complete lease-bound worker receipt")
        if orca_queue is not None and not (receipt_bound or unleased_hold):
            raise ValueError("Orca source failure receipt missing, ambiguous, or mismatched")
        if receipt_bound and not receipt_digest_matches:
            raise ValueError("worker receipt bytes do not match the exact Orca queue evidence digest")
        if (
            isinstance(lease_id, str) and re.fullmatch(r"[0-9a-f]{64}", lease_id)
            and isinstance(run_id, str) and run_id.strip()
            and len(receipts) == 1
            and isinstance(receipts[0].get("evidence_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", receipts[0]["evidence_sha256"])
        ):
            evidence_bundle = {
                "task_id": task_id,
                "base_sha": row["base_sha"],
                "run_nonce": row["run_nonce"],
                "execution_approval": approval,
                "rea": rea,
                "control_tower": control,
                "recovery_ai": recovery_result,
            }
            evidence_bundle_sha256 = hashlib.sha256(json.dumps(
                evidence_bundle, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")).hexdigest()
            incoming_record["source_failure_evidence"] = {
                "task_id": task_id,
                "base_sha": row["base_sha"],
                "lease_id": lease_id,
                "run_id": run_id,
                "queue_evidence_sha256": receipts[0]["evidence_sha256"],
                "worker_receipt": worker_receipt,
                "worker_receipt_sha256": receipts[0]["evidence_sha256"],
                "evidence_bundle_sha256": evidence_bundle_sha256,
                "evidence_bundle": evidence_bundle,
            }
        validated.append((task_id, incoming_record))
    return validated


def persist_failure_hold(
    durable_path: Path, recovery_path: Path, results_path: Path, *,
    orca_queue_path: Path | None = None, verify_only: bool = False,
    source_run_id: str | None = None, source_run_attempt: int | None = None,
    source_run_sha: str | None = None,
) -> str:
    durable = _read_json(durable_path)
    recovery = _read_json(recovery_path)
    orca_queue = _read_json(orca_queue_path) if orca_queue_path is not None else None
    incoming_records = _validated_failures(results_path, recovery, orca_queue)
    source_identity = None
    if any(value is not None for value in (source_run_id, source_run_attempt, source_run_sha)):
        if (not isinstance(source_run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", source_run_id)
                or type(source_run_attempt) is not int or source_run_attempt < 1
                or not isinstance(source_run_sha, str) or not _SHA.fullmatch(source_run_sha)):
            raise ValueError("source run identity is invalid")
        source_identity = {
            "run_id": source_run_id,
            "run_attempt": source_run_attempt,
            "head_sha": source_run_sha,
        }
    durable_recovery = durable.get("recovery_ai")
    if (
        not isinstance(durable_recovery, dict)
        or durable_recovery.get("schema_version") != 1
        or not isinstance(durable_recovery.get("tasks"), dict)
        or "checkpoint" not in durable_recovery
    ):
        raise ValueError("durable Recovery AI state is missing or invalid")
    # Validate the complete batch against the durable snapshot before mutating
    # any task record. A single conflict rejects the entire batch.
    if verify_only and source_identity is not None:
        if durable_recovery.get("last_source_run") != source_identity:
            raise ValueError("canonical Recovery AI source run identity read-back mismatch")
    for task_id, incoming in incoming_records:
        previous = durable_recovery["tasks"].get(task_id)
        if verify_only:
            if previous != incoming:
                raise ValueError(f"durable Recovery AI failure HOLD read-back mismatch: {task_id}")
            continue
        if previous is not None:
            if not isinstance(previous, dict):
                raise ValueError("existing durable task record is invalid")
            if previous.get("held") is True and incoming.get("held") is not True:
                raise ValueError("refusing to clear an existing durable HOLD")
            old_count = previous.get("consecutive_failures", 0)
            new_count = incoming.get("consecutive_failures", 0)
            if type(old_count) is not int or type(new_count) is not int or new_count < old_count:
                raise ValueError("Recovery AI failure count would move backwards")
            old_fingerprints = previous.get("fingerprints", [])
            new_fingerprints = incoming.get("fingerprints", [])
            if (not isinstance(old_fingerprints, list) or not all(isinstance(x, str) for x in old_fingerprints)
                    or not isinstance(new_fingerprints, list) or not all(isinstance(x, str) for x in new_fingerprints)):
                raise ValueError("Recovery AI fingerprint history is invalid")
            retained = old_fingerprints[-19:]
            if retained and new_fingerprints[:-1][-len(retained):] != retained:
                raise ValueError("Recovery AI fingerprint history is not monotonic")
            for key in ("hold_reason", "hold_category", "resume_requires_review", "resumed_at"):
                if key in previous and incoming.get(key) != previous[key]:
                    raise ValueError(f"Recovery AI metadata changed unexpectedly: {key}")
    if verify_only:
        return ",".join(task_id for task_id, _ in incoming_records)

    # All rows passed; apply them together to the in-memory durable document.
    for task_id, incoming in incoming_records:
        durable_recovery["tasks"][task_id] = dict(incoming)
    durable_recovery["state_updated_at"] = datetime.now(timezone.utc).isoformat()
    if source_identity is not None:
        durable_recovery["last_source_run"] = source_identity
    durable["recovery_ai"] = durable_recovery
    durable_path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=durable_path.parent, delete=False) as handle:
            temp_name = handle.name
            json.dump(durable, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, durable_path)
        temp_name = None
    finally:
        if temp_name:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
    return ",".join(task_id for task_id, _ in incoming_records)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--durable-state", type=Path, required=True)
    parser.add_argument("--local-recovery-state", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--orca-queue-state", type=Path)
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--source-run-id")
    parser.add_argument("--source-run-attempt", type=int)
    parser.add_argument("--source-run-sha")
    args = parser.parse_args()
    task_ids = persist_failure_hold(
        args.durable_state, args.local_recovery_state, args.results,
        orca_queue_path=args.orca_queue_state, verify_only=args.verify_only,
        source_run_id=args.source_run_id, source_run_attempt=args.source_run_attempt,
        source_run_sha=args.source_run_sha,
    )
    print(f"RECOVERY_AI_FAILURE_HOLD_{'VERIFIED' if args.verify_only else 'PERSISTED'}={task_ids}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

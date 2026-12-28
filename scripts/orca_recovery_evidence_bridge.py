"""Read-only bridge from multi-lease queue receipts to Recovery AI HOLD evidence.

This validates the exact source run artifact and emits a conservative HOLD
record. It never authorizes retry, resume, dispatch, patch, or HOLD clearing.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from scripts.orca_multi_lease_queue import validate_state


class RecoveryEvidenceBridgeError(ValueError):
    pass


def build_recovery_hold(
    evidence: dict[str, Any], *, repository: str, run_id: str,
    run_attempt: int, source_sha: str,
    queue_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(evidence, dict) or evidence.get("schema_version") != 1:
        raise RecoveryEvidenceBridgeError("multi_lease_evidence_schema_invalid")
    source = evidence.get("source")
    queue = evidence.get("queue")
    receipts = evidence.get("results")
    if not isinstance(source, dict) or not isinstance(queue, dict) or not isinstance(receipts, list):
        raise RecoveryEvidenceBridgeError("multi_lease_evidence_shape_invalid")
    if (
        source.get("repository") != repository
        or source.get("run_id") != run_id
        or source.get("run_attempt") != run_attempt
        or source.get("base_sha") != source_sha
        or source.get("workflow") not in {".github/workflows/distributed-autonomous-loop.yml", ".github/workflows/orca-three-worker-goal-runtime.yml", ".github/workflows/orca-one-worker-canary.yml"}
    ):
        raise RecoveryEvidenceBridgeError("multi_lease_source_provenance_mismatch")
    if (
        queue.get("branch") != "orca-state"
        or queue.get("path") != "state/multi-lease-queue.json"
        or not isinstance(queue.get("ref_sha"), str)
        or not re.fullmatch(r"[0-9a-f]{40}", queue["ref_sha"])
        or type(queue.get("revision")) is not int
        or queue["revision"] < 0
    ):
        raise RecoveryEvidenceBridgeError("multi_lease_queue_pointer_invalid")
    if queue_state is not None:
        try:
            validate_state(queue_state)
        except Exception:
            raise RecoveryEvidenceBridgeError("multi_lease_authoritative_queue_invalid") from None
        if queue_state.get("revision") != queue.get("revision"):
            raise RecoveryEvidenceBridgeError("multi_lease_queue_revision_mismatch")
        durable_receipts = queue_state.get("results", [])
        for row in receipts:
            if row not in durable_receipts:
                raise RecoveryEvidenceBridgeError("multi_lease_receipt_not_in_authoritative_queue")
    failed = []
    for row in receipts:
        if not isinstance(row, dict):
            raise RecoveryEvidenceBridgeError("multi_lease_receipt_invalid")
        if (
            row.get("source_run_id") != run_id
            or row.get("source_run_attempt") != run_attempt
            or row.get("base_sha") != source_sha
            or not isinstance(row.get("task_id"), str) or not row["task_id"]
            or not isinstance(row.get("lease_id"), str) or not row["lease_id"]
            or row.get("status") not in {"completed", "failed", "expired"}
            or not isinstance(row.get("evidence_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["evidence_sha256"])
        ):
            raise RecoveryEvidenceBridgeError("multi_lease_receipt_provenance_mismatch")
        if row["status"] == "failed":
            hold = row.get("recovery_ai_hold")
            if (
                not isinstance(hold, dict)
                or hold.get("decision") != "HOLD"
                or hold.get("fingerprint") != row["evidence_sha256"]
                or hold.get("requires_human") is not True
                or any(hold.get(k) is not False for k in (
                    "retry_authorized", "resume_authorized", "hold_clear_authorized",
                    "execution_authorized", "patch_authorized", "merge_deploy_authorized",
                ))
            ):
                raise RecoveryEvidenceBridgeError("multi_lease_failure_hold_invalid")
            failed.append({
                "task_id": row["task_id"], "lease_id": row["lease_id"],
                "status": "failed", "attempt": row.get("attempt"),
                "evidence_sha256": row["evidence_sha256"],
                "reason_code": hold.get("reason_code", "worker_failure_receipt"),
            })
    return {
        "schema_version": 1,
        "mode": "READ_ONLY",
        "status": "REVIEW_REQUIRED" if failed else "NO_FAILURE_RECEIPTS",
        "source": source,
        "queue": queue,
        "failed_receipts": failed,
        "evidence_sha256": hashlib.sha256(
            json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "requires_human": bool(failed),
        "retry_authorized": False,
        "resume_authorized": False,
        "hold_clear_authorized": False,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }


def main() -> int:
    import os
    evidence_path = Path(os.environ.get(
        "ORCA_MULTI_LEASE_EVIDENCE_PATH", "orca-multi-lease-queue.json"
    ))
    try:
        evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        queue_state = None
        queue_path = os.environ.get("ORCA_MULTI_LEASE_QUEUE_SNAPSHOT_PATH", "")
        if queue_path:
            queue_state = json.loads(Path(queue_path).read_text(encoding="utf-8"))
        result = build_recovery_hold(
            evidence, repository=os.environ["REPOSITORY"],
            run_id=os.environ["SOURCE_RUN_ID"],
            run_attempt=int(os.environ["SOURCE_RUN_ATTEMPT"]),
            source_sha=os.environ["SOURCE_SHA"],
            queue_state=queue_state,
        )
    except Exception as exc:
        reason = str(exc) if isinstance(exc, RecoveryEvidenceBridgeError) else "multi_lease_evidence_unavailable_or_invalid"
        print(json.dumps({"status": "BLOCKED", "reason_code": reason[:120],
                          "retry_authorized": False, "hold_clear_authorized": False,
                          "execution_authorized": False, "patch_authorized": False,
                          "merge_deploy_authorized": False}, sort_keys=True))
        return 2
    output = Path(os.environ.get("GITHUB_OUTPUT", "/dev/null"))
    with output.open("a", encoding="utf-8") as stream:
        stream.write("status=" + result["status"] + "\n")
        stream.write("failed_count=" + str(len(result["failed_receipts"])) + "\n")
    Path(os.environ.get("RUNNER_TEMP", "/tmp")).joinpath(
        "orca-recovery-hold-evidence.json"
    ).write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

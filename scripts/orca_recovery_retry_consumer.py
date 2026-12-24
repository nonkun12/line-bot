"""Verify and atomically consume a signed Recovery admission for human review only.

The caller supplies the exact attempt-scoped GitHub artifact ZIP and a fresh
read-back of the durable Recovery AI state. This module never dispatches a
retry, executes repair, clears HOLD, applies patches, merges, or deploys.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
from scripts.orca_multi_lease_queue import validate_state
from scripts.orca_multi_lease_retry_admission import (
    AtomicRetryAdmissionError,
    consume_retry_admission_atomically,
)
from scripts.persist_recovery_failure_hold import persist_failure_hold

_REQUIRED_ARTIFACT_FILES = {
    "minimal-autonomous-loop.jsonl",
    "recovery-ai-state.json",
    "recovery-ai-state-readback.json",
    "orca-multi-lease-queue.json",
}


class RecoveryRetryConsumerError(ValueError):
    """Source evidence or signed Recovery admission is not eligible."""


def _artifact_members(archive: zipfile.ZipFile) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    for info in archive.infolist():
        if info.is_dir():
            continue
        name = Path(info.filename).name
        if name not in _REQUIRED_ARTIFACT_FILES:
            continue
        if name in found or info.file_size > 20_000_000:
            raise RecoveryRetryConsumerError("source_artifact_member_ambiguous_or_oversized")
        found[name] = archive.read(info)
    if set(found) != _REQUIRED_ARTIFACT_FILES:
        raise RecoveryRetryConsumerError("source_artifact_evidence_incomplete")
    return found


def _json_object(raw: bytes, reason: str) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        raise RecoveryRetryConsumerError(reason) from None
    if not isinstance(value, dict):
        raise RecoveryRetryConsumerError(reason)
    return value


def consume_for_review(
    *,
    artifact_zip: Path,
    durable_readback: Path,
    admission_path: Path,
    repository: str,
    source_run_id: str,
    source_run_attempt: int,
    source_sha: str,
    public_keys: dict[str, str],
    store: Any,
    now=None,
) -> dict[str, Any]:
    """Verify exact failure/HOLD/lease evidence, then consume signature with CAS."""
    try:
        archive_bytes = artifact_zip.read_bytes()
        artifact_digest = hashlib.sha256(archive_bytes).hexdigest()
        with zipfile.ZipFile(artifact_zip) as archive:
            files = _artifact_members(archive)

        results_raw = files["minimal-autonomous-loop.jsonl"]
        result_lines = [line for line in results_raw.decode("utf-8").splitlines() if line.strip()]
        if len(result_lines) != 1:
            raise RecoveryRetryConsumerError("single_failed_task_result_required")
        try:
            task_result = json.loads(result_lines[0])
        except json.JSONDecodeError:
            raise RecoveryRetryConsumerError("task_result_json_invalid") from None
        if not isinstance(task_result, dict) or task_result.get("status") != "FAIL":
            raise RecoveryRetryConsumerError("source_task_result_not_fail")
        task_id = task_result.get("task_id")
        if (
            not isinstance(task_id, str) or not task_id
            or task_result.get("base_sha") != source_sha
            or type(task_result.get("exit_code")) is not int
            or task_result["exit_code"] == 0
        ):
            raise RecoveryRetryConsumerError("source_task_identity_or_failure_invalid")

        readback_raw = files["recovery-ai-state-readback.json"]
        durable_raw = durable_readback.read_bytes()
        if readback_raw != durable_raw:
            raise RecoveryRetryConsumerError("durable_recovery_readback_changed")
        recovery_raw = files["recovery-ai-state.json"]
        queue_artifact = _json_object(
            files["orca-multi-lease-queue.json"], "source_queue_snapshot_invalid"
        )
        validate_state(queue_artifact)

        with tempfile.TemporaryDirectory(prefix="orca-recovery-admission-") as temp:
            root = Path(temp)
            results_path = root / "minimal-autonomous-loop.jsonl"
            recovery_path = root / "recovery-ai-state.json"
            durable_path = root / "recovery-ai-state-readback.json"
            results_path.write_bytes(results_raw)
            recovery_path.write_bytes(recovery_raw)
            durable_path.write_bytes(durable_raw)
            # Reuse the canonical validator that originally persisted the
            # durable HOLD; verify-only cannot mutate the read-back document.
            persisted_task_id = persist_failure_hold(
                durable_path, recovery_path, results_path, verify_only=True
            )
            if persisted_task_id != task_id:
                raise RecoveryRetryConsumerError("durable_recovery_task_mismatch")

        admission = _json_object(
            admission_path.read_bytes(), "signed_retry_admission_json_invalid"
        )
        ref_sha, state = store.load()
        validate_state(state)
        if queue_artifact.get("revision") > state.get("revision"):
            raise RecoveryRetryConsumerError("source_queue_snapshot_from_future")

        matching = [
            row for row in state.get("results", [])
            if isinstance(row, dict)
            and row.get("task_id") == task_id
            and row.get("source_run_id") == source_run_id
            and row.get("source_run_attempt") == source_run_attempt
            and row.get("base_sha") == source_sha
            and row.get("status") == "failed"
        ]
        if len(matching) != 1:
            raise RecoveryRetryConsumerError("durable_failed_lease_receipt_missing_or_ambiguous")
        receipt = matching[0]
        artifact_matching = [
            row for row in queue_artifact.get("results", [])
            if isinstance(row, dict) and row.get("lease_id") == receipt.get("lease_id")
        ]
        if len(artifact_matching) != 1 or artifact_matching[0] != receipt:
            raise RecoveryRetryConsumerError("source_queue_receipt_mismatch")

        task_rows = [
            row for row in state.get("tasks", [])
            if isinstance(row, dict) and row.get("task_id") == task_id
        ]
        if len(task_rows) != 1:
            raise RecoveryRetryConsumerError("durable_queue_task_missing_or_ambiguous")
        task = task_rows[0]
        if (
            task.get("status") != "failed"
            or task.get("active_lease_id") is not None
            or receipt.get("lease_id") in state.get("leases", {})
            or type(task.get("attempts")) is not int
            or type(task.get("max_attempts")) is not int
            or task["attempts"] >= task["max_attempts"]
        ):
            raise RecoveryRetryConsumerError("retry_task_not_eligible_or_attempts_exhausted")

        expected = {
            "source_repository": repository,
            "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
            "source_run_id": source_run_id,
            "source_run_attempt": source_run_attempt,
            "source_sha": source_sha,
            "artifact_sha256": artifact_digest,
            "task_id": task_id,
            "lease_id": receipt["lease_id"],
            "queue_revision": state["revision"],
            "recovery_evidence_sha256": hashlib.sha256(durable_raw).hexdigest(),
        }
        result = consume_retry_admission_atomically(
            store, admission, expected, public_keys, now=now
        )
        return {
            "status": result["status"],
            "reason_code": "signed_admission_consumed_for_human_review",
            "task_id": task_id,
            "queue_revision": result["queue_revision"],
            "queue_commit_sha": result["commit_sha"],
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
    except (RecoveryRetryConsumerError, AtomicRetryAdmissionError) as exc:
        return {
            "status": "HOLD",
            "reason_code": str(exc)[:120],
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
    except Exception as exc:
        return {
            "status": "HOLD",
            "reason_code": "recovery_retry_consumer_failed:" + type(exc).__name__,
            "retry_authorized": False,
            "dispatch_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-zip", type=Path, required=True)
    parser.add_argument("--durable-readback", type=Path, required=True)
    parser.add_argument("--admission", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-run-attempt", type=int, required=True)
    parser.add_argument("--source-sha", required=True)
    args = parser.parse_args()
    try:
        public_keys = json.loads(os.environ.get("ORCA_RECOVERY_APPROVAL_PUBLIC_KEYS_JSON", ""))
    except (TypeError, ValueError):
        public_keys = None
    if not isinstance(public_keys, dict) or not public_keys:
        result = {
            "status": "HOLD", "reason_code": "recovery_approval_public_keys_unconfigured",
            "retry_authorized": False, "dispatch_authorized": False,
            "patch_authorized": False, "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
    else:
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
        if not token or repository != args.repository:
            result = {
                "status": "HOLD", "reason_code": "github_store_identity_missing_or_mismatched",
                "retry_authorized": False, "dispatch_authorized": False,
                "patch_authorized": False, "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            }
        else:
            store = GitHubMultiLeaseStateStore(
                token=token, repository=repository,
                branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
                path=os.environ.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
            )
            result = consume_for_review(
                artifact_zip=args.artifact_zip,
                durable_readback=args.durable_readback,
                admission_path=args.admission,
                repository=args.repository,
                source_run_id=args.source_run_id,
                source_run_attempt=args.source_run_attempt,
                source_sha=args.source_sha,
                public_keys=public_keys,
                store=store,
            )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

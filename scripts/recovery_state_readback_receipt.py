"""Create a SHA-bound receipt for the remote GitHub durable-state readback.

The caller must first fetch the durable-state branch and prove that its remote
commit SHA equals the just-pushed commit. This module validates the checked-out
readback document and binds its canonical digest to that exact commit and task.
It grants no execution, patch, HOLD-clear, merge, or deploy authority.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any

SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TASK_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def _canonical_sha256(value: dict[str, Any]) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def create_readback_receipt(
    state: dict[str, Any],
    *,
    task_id: str,
    repair_sha: str,
    failure_run_id: int,
    pytest_run_id: int,
    rea_run_id: int,
    state_commit_sha: str,
) -> dict[str, Any]:
    """Validate the exact reviewed task state and return a deterministic receipt."""
    if not isinstance(state, dict):
        raise ValueError("durable state must be an object")
    if not isinstance(task_id, str) or not TASK_RE.fullmatch(task_id):
        raise ValueError("task ID invalid")
    if not isinstance(repair_sha, str) or not SHA1_RE.fullmatch(repair_sha):
        raise ValueError("repair SHA invalid")
    if not isinstance(state_commit_sha, str) or not SHA1_RE.fullmatch(state_commit_sha):
        raise ValueError("durable state commit SHA invalid")
    run_ids = (failure_run_id, pytest_run_id, rea_run_id)
    if any(type(value) is not int or value < 1 for value in run_ids) or len(set(run_ids)) != 3:
        raise ValueError("evidence run IDs must be distinct positive integers")

    recovery = state.get("recovery_ai")
    tasks = recovery.get("tasks") if isinstance(recovery, dict) else None
    record = tasks.get(task_id) if isinstance(tasks, dict) else None
    if (
        not isinstance(record, dict)
        or record.get("held") is not False
        or record.get("resume_requires_review") is not False
        or record.get("resume_reviewed_evidence_status") != "VERIFIED"
        or record.get("resume_reviewed_repair_sha") != repair_sha
        or record.get("resume_reviewed_failure_run_id") != failure_run_id
        or record.get("resume_reviewed_pytest_run_id") != pytest_run_id
        or record.get("resume_reviewed_rea_run_id") != rea_run_id
    ):
        raise ValueError("durable task readback does not match verified resume evidence")

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "receipt_type": "recovery_state_readback",
        "task_id": task_id,
        "repair_sha": repair_sha,
        "failure_run_id": failure_run_id,
        "pytest_run_id": pytest_run_id,
        "rea_run_id": rea_run_id,
        "state_commit_sha": state_commit_sha,
        "state_document_sha256": _canonical_sha256(state),
        "readback_verified": True,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }
    receipt["receipt_sha256"] = _canonical_sha256(receipt)
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--repair-sha", required=True)
    parser.add_argument("--failure-run-id", required=True, type=int)
    parser.add_argument("--pytest-run-id", required=True, type=int)
    parser.add_argument("--rea-run-id", required=True, type=int)
    parser.add_argument("--state-commit-sha", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        state = json.loads(Path(args.state_file).read_text(encoding="utf-8"))
        receipt = create_readback_receipt(
            state,
            task_id=args.task_id,
            repair_sha=args.repair_sha,
            failure_run_id=args.failure_run_id,
            pytest_run_id=args.pytest_run_id,
            rea_run_id=args.rea_run_id,
            state_commit_sha=args.state_commit_sha,
        )
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        print(f"Recovery state readback receipt BLOCKED: {type(exc).__name__}: {exc}")
        return 1
    print(f"RECOVERY_STATE_READBACK_RECEIPT=PASS task_id={args.task_id} receipt_sha256={receipt['receipt_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

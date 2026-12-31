"""Recognize only authenticated pre-execution approval blocks as no-execution evidence.

This is a reporting/read-only classification helper. It never authorizes task
execution, publication, patch application, merge, or deployment.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_ALLOWED_REASONS = {
    "approval_missing_invalid_or_consumed",
    "independent_execution_approval_missing_or_invalid",
    "catalog_execution_preapproval_missing_or_invalid",
}
_FALSE_AUTHORITY_FIELDS = (
    "execution_authorized",
    "patch_authorized",
    "hold_clear_authorized",
    "merge_deploy_authorized",
)


def is_verified_preexecution_approval_block(
    rows: Any, *, expected_sha: str
) -> bool:
    """Return True only when every row proves approval was denied before execution."""
    if not isinstance(expected_sha, str) or not _SHA_RE.fullmatch(expected_sha):
        return False
    if not isinstance(rows, list) or not rows or len(rows) > 4:
        return False

    for row in rows:
        if not isinstance(row, dict):
            return False
        evidence = row.get("gate_evidence")
        if (
            row.get("status") != "BLOCKED"
            or row.get("exit_code") != 81
            or not isinstance(row.get("task_id"), str)
            or not row["task_id"].strip()
            or row.get("base_sha") != expected_sha
            or row.get("produced_sha") != expected_sha
            or not isinstance(evidence, dict)
            or evidence.get("gate") != "BLOCKED"
            or evidence.get("gate_name") != "execution_approval"
            or evidence.get("exit_code") != 81
            or evidence.get("reason_code") not in _ALLOWED_REASONS
            or any(evidence.get(key) is not False for key in _FALSE_AUTHORITY_FIELDS)
            or row.get("failure_reason")
            != f"guarded_runtime_gate:execution_approval:{evidence.get('reason_code')}"
        ):
            return False
    return True


def is_verified_nonmutating_safety_block(rows: Any, *, expected_sha: str) -> bool:
    """Recognize BLOCKED evidence only when every task is pinned to the unchanged base.

    The workflow separately verifies HEAD and a clean worktree before using this
    classification. This function never treats BLOCKED as publishable or executable.
    """
    if not isinstance(expected_sha, str) or not _SHA_RE.fullmatch(expected_sha):
        return False
    if not isinstance(rows, list) or not rows or len(rows) > 4:
        return False
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("status") != "BLOCKED"
            or not isinstance(row.get("task_id"), str)
            or not row["task_id"].strip()
            or row.get("base_sha") != expected_sha
            or row.get("produced_sha") != expected_sha
            or not isinstance(row.get("failure_reason"), str)
            or not row["failure_reason"].strip()
        ):
            return False
    return True



def is_verified_postgeneration_finalized_block(
    rows: Any,
    *,
    reconciliation: Any,
    expected_sha: str,
    publish_outcome: str,
    candidate_published: str,
) -> bool:
    """Recognize a finalized, unpublished BLOCKED result as a safe state no-op.

    This classification never authorizes completion, publication, patching, or
    resumption. The workflow separately verifies unchanged HEAD and a clean tree.
    """
    if not isinstance(expected_sha, str) or not _SHA_RE.fullmatch(expected_sha):
        return False
    if publish_outcome != "skipped" or candidate_published == "true":
        return False
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    row = rows[0]
    produced_sha = row.get("produced_sha")
    if (
        row.get("status") != "BLOCKED"
        or row.get("task_completed") is not False
        or row.get("finalization_state") != "FINALIZED_BLOCKED"
        or row.get("base_sha") != expected_sha
        or not isinstance(produced_sha, str)
        or not _SHA_RE.fullmatch(produced_sha)
        or row.get("failure_reason") != "rea_artifact_hold"
    ):
        return False
    if not isinstance(reconciliation, dict):
        return False
    if (
        reconciliation.get("status") != "BLOCKED"
        or reconciliation.get("task_completed") is not False
        or reconciliation.get("completion_authorized") is not False
        or reconciliation.get("execution_authorized") is not False
        or reconciliation.get("patch_authorized") is not False
        or reconciliation.get("hold_clear_authorized") is not False
        or reconciliation.get("merge_deploy_authorized") is not False
        or reconciliation.get("recovery_ai_resume_authorized") is not False
        or reconciliation.get("recovery_ai_hold_preserved") is not True
        or reconciliation.get("human_review_required") is not True
        or reconciliation.get("reason")
        != "independent_verification_or_finalization_guard_blocked"
    ):
        return False
    return True

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--allow-nonmutating-safety-block", action="store_true")
    parser.add_argument("--allow-finalized-blocked-noop", action="store_true")
    parser.add_argument("--reconciliation")
    parser.add_argument("--publish-outcome", default="unknown")
    parser.add_argument("--candidate-published", default="unknown")
    args = parser.parse_args()
    try:
        rows = [
            json.loads(line)
            for line in Path(args.results).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except (OSError, json.JSONDecodeError):
        print("PREEXECUTION_BLOCKED_EVIDENCE=INVALID")
        return 2
    verified = is_verified_preexecution_approval_block(rows, expected_sha=args.expected_sha)
    if not verified and args.allow_nonmutating_safety_block:
        verified = is_verified_nonmutating_safety_block(rows, expected_sha=args.expected_sha)
    if not verified and args.allow_finalized_blocked_noop:
        if not args.reconciliation:
            print("FINALIZED_BLOCKED_NOOP=INVALID")
            return 2
        try:
            reconciliation = json.loads(
                Path(args.reconciliation).read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            print("FINALIZED_BLOCKED_NOOP=INVALID")
            return 2
        verified = is_verified_postgeneration_finalized_block(
            rows,
            reconciliation=reconciliation,
            expected_sha=args.expected_sha,
            publish_outcome=args.publish_outcome,
            candidate_published=args.candidate_published,
        )
        if verified:
            print("FINALIZED_BLOCKED_NOOP=VERIFIED")
            return 0
    if not verified:
        print("PREEXECUTION_BLOCKED_EVIDENCE=NOT_VERIFIED")
        return 1
    print("PREEXECUTION_BLOCKED_EVIDENCE=VERIFIED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

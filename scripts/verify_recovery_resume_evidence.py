"""Fail-closed verifier for evidence required before Recovery AI resume review.

This command validates GitHub Actions run metadata and downloaded receipts. It
never changes durable state and never grants execution, patch, HOLD-clear, merge,
or deploy authority.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any


REPOSITORY = "nonkun12/line-bot"
FAILURE_WORKFLOW = ".github/workflows/distributed-autonomous-loop.yml"
PYTEST_WORKFLOW = ".github/workflows/pytest.yml"
REA_WORKFLOW = ".github/workflows/rea-independent-verification.yml"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")


def _read_json(path: str | Path) -> dict[str, Any]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("evidence JSON unreadable") from exc
    if not isinstance(value, dict):
        raise ValueError("evidence JSON must be an object")
    return value


def _check_run(
    run: dict[str, Any], *, run_id: int, workflow_path: str,
    conclusion: str, expected_sha: str | None = None,
) -> None:
    if type(run.get("id")) is not int or run["id"] != run_id:
        raise ValueError("workflow run ID mismatch")
    if run.get("path") != workflow_path:
        raise ValueError("workflow path mismatch")
    if run.get("conclusion") != conclusion:
        raise ValueError("workflow conclusion is not acceptable")
    attempt = run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ValueError("workflow run attempt missing or invalid")
    repository = run.get("repository")
    if not isinstance(repository, dict) or repository.get("full_name") != REPOSITORY:
        raise ValueError("workflow repository mismatch")
    if expected_sha is not None and run.get("head_sha") != expected_sha:
        raise ValueError("workflow commit SHA mismatch")


def validate_resume_evidence(
    *,
    task_id: str,
    repair_sha: str,
    failure_run_id: int,
    pytest_run_id: int,
    rea_run_id: int,
    confirm_cause_fixed: bool,
    durable_state: dict[str, Any],
    failure_run: dict[str, Any],
    failure_log: str,
    pytest_run: dict[str, Any],
    pytest_receipt: dict[str, Any],
    rea_run: dict[str, Any],
    rea_receipt: dict[str, Any],
    failure_results: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Validate one task's failure, exact-SHA test and REA evidence."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id):
        raise ValueError("invalid task ID")
    if not SHA_RE.fullmatch(repair_sha):
        raise ValueError("repair SHA invalid")
    if confirm_cause_fixed is not True:
        raise ValueError("explicit cause-fixed human confirmation is required")
    if len({failure_run_id, pytest_run_id, rea_run_id}) != 3:
        raise ValueError("evidence run IDs must be distinct")

    recovery = durable_state.get("recovery_ai")
    tasks = recovery.get("tasks") if isinstance(recovery, dict) else None
    record = tasks.get(task_id) if isinstance(tasks, dict) else None
    if not isinstance(record, dict):
        raise ValueError("durable task recovery record missing")
    review_pending = record.get("held") is False and record.get("resume_requires_review") is True
    review_completed_unbound = (
        record.get("held") is False
        and record.get("resume_requires_review") is False
        and isinstance(record.get("resume_reviewed_at"), str)
        and bool(record.get("resume_reviewed_at"))
        and "resume_reviewed_evidence_status" not in record
    )
    if not (review_pending or review_completed_unbound):
        raise ValueError("task is not awaiting or eligible for evidence backfill")
    fingerprint = record.get("last_fingerprint")
    if not isinstance(fingerprint, str) or not FINGERPRINT_RE.fullmatch(fingerprint):
        raise ValueError("durable failure fingerprint missing or invalid")

    _check_run(
        failure_run, run_id=failure_run_id,
        workflow_path=FAILURE_WORKFLOW, conclusion="failure",
    )
    halt_marker = f"MINIMAL_LOOP:HALT task={task_id}"
    if halt_marker in failure_log:
        if fingerprint not in failure_log:
            raise ValueError("durable failure fingerprint mismatch")
    elif "MINIMAL_LOOP:HALT task=" in failure_log:
        raise ValueError("exact task halted marker mismatch")
    else:
        # The Loop stores task-scoped failure identity in its attempt-scoped
        # minimal-loop artifact. The outer Actions log may contain only a
        # generic child-runner HALT marker, so bind the exact JSONL record to
        # the durable Recovery AI provenance instead of rejecting valid proof.
        matching_results = [
            item for item in (failure_results or [])
            if isinstance(item, dict) and item.get("task_id") == task_id
        ]
        if len(matching_results) != 1:
            raise ValueError("failure artifact does not prove exactly one result for the task")
        result = matching_results[0]
        recovery_result = result.get("recovery_ai")
        decision = recovery_result.get("decision") if isinstance(recovery_result, dict) else None
        provenance = record.get("failure_provenance")
        if (
            not isinstance(provenance, dict)
            or provenance.get("source_run_id") != failure_run_id
            or provenance.get("source_run_attempt") != failure_run.get("run_attempt")
            or provenance.get("result_status") != "FAIL"
            or result.get("status") != "FAIL"
            or type(result.get("exit_code")) is not int
            or result.get("exit_code") == 0
            or provenance.get("exit_code") != result.get("exit_code")
            or result.get("base_sha") != failure_run.get("head_sha")
            or provenance.get("base_sha") != result.get("base_sha")
            or provenance.get("produced_sha") != result.get("produced_sha")
            or not isinstance(recovery_result, dict)
            or recovery_result.get("recorded") is not True
            or recovery_result.get("status") != "FAIL"
            or not isinstance(decision, dict)
            or decision.get("action") != "HOLD"
            or decision.get("task_id") != task_id
            or decision.get("requires_human") is not True
            or decision.get("fingerprint") != fingerprint
        ):
            raise ValueError("failure artifact does not bind task, run, and durable fingerprint")

    _check_run(
        pytest_run, run_id=pytest_run_id, workflow_path=PYTEST_WORKFLOW,
        conclusion="success", expected_sha=repair_sha,
    )
    if (
        pytest_receipt.get("schema_version") != 1
        or pytest_receipt.get("receipt_type") != "pytest_verification"
        or type(pytest_receipt.get("run_attempt")) is not int
        or pytest_receipt.get("run_attempt") != pytest_run.get("run_attempt")
        or pytest_receipt.get("run_id") != pytest_run_id
        or pytest_receipt.get("repository") != REPOSITORY
        or pytest_receipt.get("workflow") != "Pytest"
        or pytest_receipt.get("verified_sha") != repair_sha
        or pytest_receipt.get("test_outcome") != "SUCCESS"
        or pytest_receipt.get("job_outcome") != "SUCCESS"
        or pytest_receipt.get("test_success") is not True
    ):
        raise ValueError("pytest receipt provenance or outcome invalid")
    if not isinstance(pytest_receipt.get("workflow_ref"), str) or (
        f"{REPOSITORY}/{PYTEST_WORKFLOW}@" not in pytest_receipt["workflow_ref"]
    ):
        raise ValueError("pytest workflow reference invalid")

    # A workflow_run-triggered REA executes from the trusted default branch.
    # Its Actions run head_sha identifies that workflow context, not the PR
    # candidate; the SHA-bound receipt is the authoritative scanned target.
    _check_run(
        rea_run, run_id=rea_run_id, workflow_path=REA_WORKFLOW,
        conclusion="success",
    )
    if rea_run.get("event") != "workflow_run" or rea_run.get("head_branch") != "main":
        raise ValueError("REA run is not a trusted default-branch workflow_run")
    finding_count = rea_receipt.get("rea_finding_count")
    diff_digest = rea_receipt.get("rea_diff_sha256")
    if (
        rea_receipt.get("schema_version") != 2
        or type(rea_receipt.get("run_attempt")) is not int
        or rea_receipt.get("run_attempt") != rea_run.get("run_attempt")
        or rea_receipt.get("run_id") != rea_run_id
        or rea_receipt.get("verified_sha") != repair_sha
        or not SHA_RE.fullmatch(rea_receipt.get("base_sha", ""))
        or rea_receipt.get("test_outcome") != "SUCCESS"
        or rea_receipt.get("identity_outcome") != "SUCCESS"
        or rea_receipt.get("risk") not in {"LOW", "MEDIUM"}
        or type(finding_count) is not int or finding_count < 0
        or not isinstance(diff_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", diff_digest)
    ):
        raise ValueError("REA receipt provenance or outcome invalid")

    for receipt in (pytest_receipt, rea_receipt):
        for authority in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "recovery_ai_resume_authorized", "merge_deploy_authorized",
        ):
            if receipt.get(authority, False) is not False:
                raise ValueError("evidence receipt contains forbidden authority")

    return {
        "status": "EVIDENCE_VERIFIED_PENDING_HUMAN_REVIEW",
        "task_id": task_id,
        "failure_fingerprint": fingerprint,
        "repair_sha": repair_sha,
        "failure_run_id": failure_run_id,
        "pytest_run_id": pytest_run_id,
        "rea_run_id": rea_run_id,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "recovery_ai_resume_authorized": False,
        "merge_deploy_authorized": False,
    }


def _read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as exc:
        raise ValueError("failure result artifact unreadable") from exc
    for line in lines:
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("failure result artifact contains invalid JSONL") from exc
        if not isinstance(value, dict):
            raise ValueError("failure result artifact record must be an object")
        records.append(value)
    if not records:
        raise ValueError("failure result artifact is empty")
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--repair-sha", required=True)
    parser.add_argument("--failure-run-id", required=True, type=int)
    parser.add_argument("--pytest-run-id", required=True, type=int)
    parser.add_argument("--rea-run-id", required=True, type=int)
    parser.add_argument("--confirm-cause-fixed", action="store_true")
    parser.add_argument("--state-file", required=True)
    parser.add_argument("--failure-run-file", required=True)
    parser.add_argument("--failure-log-file", required=True)
    parser.add_argument("--failure-results-jsonl", required=True)
    parser.add_argument("--pytest-run-file", required=True)
    parser.add_argument("--pytest-receipt-file", required=True)
    parser.add_argument("--rea-run-file", required=True)
    parser.add_argument("--rea-receipt-file", required=True)
    parser.add_argument("--evidence-output", required=True)
    args = parser.parse_args()

    try:
        result = validate_resume_evidence(
            task_id=args.task_id,
            repair_sha=args.repair_sha,
            failure_run_id=args.failure_run_id,
            pytest_run_id=args.pytest_run_id,
            rea_run_id=args.rea_run_id,
            confirm_cause_fixed=args.confirm_cause_fixed,
            durable_state=_read_json(args.state_file),
            failure_run=_read_json(args.failure_run_file),
            failure_log=Path(args.failure_log_file).read_text(encoding="utf-8"),
            failure_results=_read_jsonl(args.failure_results_jsonl),
            pytest_run=_read_json(args.pytest_run_file),
            pytest_receipt=_read_json(args.pytest_receipt_file),
            rea_run=_read_json(args.rea_run_file),
            rea_receipt=_read_json(args.rea_receipt_file),
        )
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"Recovery resume evidence blocked: {type(exc).__name__}: {exc}")
        return 1
    output_path = Path(args.evidence_output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

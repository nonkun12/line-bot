"""Create bounded, review-only GitHub Issue drafts from validated exhaustion findings.

The output contains test-only task specs marked for human review. This module
never creates issues, edits the queue/catalog, or grants execution approval.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.autonomous_task_target_allowlist import TARGETS
from scripts.autonomous_task_candidate_contract import build_review_instruction
from typing import Any

MAX_DRAFTS = 4
# Bound the active human-review window without letting abandoned issues block discovery forever.
MAX_OPEN_REVIEW_ISSUES = 4
# Stale review-only candidates remain deduplicated but stop blocking fresh discovery.
REVIEW_ISSUE_STALE_AFTER_DAYS = 14
TASK_ID = re.compile(r"^review-coverage-gap-[a-f0-9]{10}$")
FINGERPRINT = re.compile(r"^[a-f0-9]{64}$")
FUNCTION = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
SPEC_MARKER = "<!-- autonomous-task-spec -->"
CLOSING_ISSUE_REFERENCE = re.compile(
    r"\b(?:close[sd]?|fix(?:es|ed)?|resolve[sd]?)\s+(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#([1-9][0-9]*)\b",
    re.IGNORECASE,
)

def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid issue-draft input") from exc


def _existing_task_ids(issues: object) -> set[str]:
    if not isinstance(issues, list):
        raise ValueError("existing issues must be a list")
    found: set[str] = set()
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("existing issue entry must be an object")
        body = issue.get("body")
        if not isinstance(body, str) or body.count(SPEC_MARKER) != 2:
            continue
        try:
            _, raw, _ = body.split(SPEC_MARKER)
            spec = json.loads(raw.strip())
        except (ValueError, TypeError):
            continue
        if isinstance(spec, dict) and isinstance(spec.get("id"), str) and TASK_ID.fullmatch(spec["id"]):
            found.add(spec["id"])
    return found


def _review_issue_counts(
    issues: object,
    covered_issue_numbers: set[int] | None = None,
    *,
    now: datetime | None = None,
) -> tuple[int, int]:
    """Return (active, stale) review backlog counts.

    Missing, malformed, naive, or future timestamps remain active fail-closed.
    Stale issues are never closed or deleted; they continue to deduplicate task IDs.
    """
    if not isinstance(issues, list):
        raise ValueError("existing issues must be a list")
    covered_issue_numbers = covered_issue_numbers or set()
    reference_time = now or datetime.now(timezone.utc)
    if reference_time.tzinfo is None:
        raise ValueError("review backlog reference time must be timezone-aware")
    active = 0
    stale = 0
    for issue in issues:
        if not isinstance(issue, dict):
            raise ValueError("existing issue entry must be an object")
        if issue.get("state") != "open":
            continue
        issue_number = issue.get("number")
        if type(issue_number) is int and issue_number in covered_issue_numbers:
            continue
        labels = issue.get("labels", [])
        if not isinstance(labels, list):
            raise ValueError("existing issue labels must be a list")
        label_names = {
            item.get("name") for item in labels if isinstance(item, dict)
        }
        if "autonomous-task-candidate" not in label_names:
            continue
        body = issue.get("body")
        if not isinstance(body, str) or body.count(SPEC_MARKER) != 2:
            continue
        explicitly_review_only = (
            "Queue admission: not authorized" in body
            or "実行承認ではありません" in body
        )
        # A contradictory label must not hide an explicitly review-only issue
        # from the backlog cap. This does not grant runtime execution authority.
        if (
            "autonomous-task-execution-approved" in label_names
            and not explicitly_review_only
        ):
            continue
        try:
            _, raw, _ = body.split(SPEC_MARKER)
            spec = json.loads(raw.strip())
        except (ValueError, TypeError):
            continue
        task_id = spec.get("id") if isinstance(spec, dict) else None
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            continue

        updated_at = issue.get("updated_at")
        is_stale = False
        if isinstance(updated_at, str):
            try:
                updated = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                if updated.tzinfo is not None and updated <= reference_time:
                    is_stale = (
                        reference_time - updated
                        >= timedelta(days=REVIEW_ISSUE_STALE_AFTER_DAYS)
                    )
            except ValueError:
                pass
        if is_stale:
            stale += 1
        else:
            active += 1
    return active, stale


def _open_review_issue_count(
    issues: object,
    covered_issue_numbers: set[int] | None = None,
    *,
    now: datetime | None = None,
) -> int:
    """Count open candidate issues still inside the active human-review window."""
    return _review_issue_counts(issues, covered_issue_numbers, now=now)[0]

def _open_pr_closing_issue_numbers(pull_requests: object) -> set[int]:
    """Return issue numbers already covered by an open PR using GitHub closing syntax."""
    if not isinstance(pull_requests, list):
        raise ValueError("pull requests must be a list")
    covered: set[int] = set()
    for pull_request in pull_requests:
        if not isinstance(pull_request, dict):
            raise ValueError("pull request entry must be an object")
        if pull_request.get("state") != "open" or pull_request.get("merged_at") is not None:
            continue
        body = pull_request.get("body")
        if isinstance(body, str):
            covered.update(int(match) for match in CLOSING_ISSUE_REFERENCE.findall(body))
    return covered


def build_issue_drafts(
    report: object,
    issues: object,
    pull_requests: object | None = None,
    *,
    now: datetime | None = None,
) -> list[dict[str, str]]:
    if not isinstance(report, dict):
        raise ValueError("analyzer report must be an object")
    if report.get("status") != "REVIEW_REQUIRED":
        if report.get("status") == "NO_SAFE_CANDIDATE" and report.get("candidate_count") == 0 and report.get("candidates") == []:
            return []
        raise ValueError("analyzer report is not reviewable")
    safety = report.get("safety")
    if not isinstance(safety, dict) or safety.get("read_only") is not True or safety.get("requires_human_review") is not True or safety.get("candidates_executable") is not False:
        raise ValueError("analyzer safety contract is invalid")
    candidates = report.get("candidates")
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= MAX_DRAFTS or report.get("candidate_count") != len(candidates):
        raise ValueError("analyzer candidate count is invalid")

    existing = _existing_task_ids(issues)
    covered_issue_numbers = _open_pr_closing_issue_numbers(
        [] if pull_requests is None else pull_requests
    )
    open_review_count, _ = _review_issue_counts(issues, covered_issue_numbers, now=now)
    remaining_capacity = MAX_OPEN_REVIEW_ISSUES - open_review_count
    if remaining_capacity <= 0:
        return []
    seen: set[str] = set()
    drafts: list[dict[str, str]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            raise ValueError("analyzer candidate must be an object")
        task_id = candidate.get("id")
        test_path = candidate.get("target_test")
        evidence = candidate.get("evidence")
        function = candidate.get("source_function")
        fingerprint = candidate.get("fingerprint")
        matching = [pair for pair in TARGETS if pair[1] == test_path]
        if (
            not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id)
            or len(matching) != 1
            or not isinstance(function, str) or not FUNCTION.fullmatch(function)
            or not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint)
            or not isinstance(evidence, str)
            or not re.fullmatch(re.escape(matching[0][0]) + r":[1-9][0-9]*", evidence)
            or candidate.get("status") != "REVIEW_REQUIRED"
        ):
            raise ValueError("analyzer candidate evidence is invalid")
        if task_id in seen:
            continue
        seen.add(task_id)
        if task_id in existing:
            continue

        instruction = build_review_instruction(test_path, function, evidence)
        spec = {"id": task_id, "instruction": instruction, "allowed_paths": [test_path]}
        body = (
            "## 自動生成されたレビュー専用タスク候補\n\n"
            "このIssueは候補の記録です。**実行承認ではありません。**\n"
            "人手で既存テストとの重複・間接カバレッジを確認してください。\n\n"
            f"- Source evidence: `{evidence}`\n"
            f"- Source function: `{function}`\n"
            f"- Analyzer fingerprint: `{fingerprint}`\n"
            "- Allowed change: 指定されたテストファイル1つのみ\n"
            "- Queue admission: not authorized\n\n"
            f"{SPEC_MARKER}\n{json.dumps(spec, ensure_ascii=False, sort_keys=True)}\n{SPEC_MARKER}"
        )
        drafts.append({
            "title": f"Review-only test task: {function}"[:180],
            "body": body,
            "task_id": task_id,
        })
        if len(drafts) >= remaining_capacity:
            break
    return drafts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--issues", type=Path, required=True)
    parser.add_argument("--pull-requests", type=Path, default=None)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        pull_requests = _load(args.pull_requests) if args.pull_requests is not None else []
        report = _load(args.report)
        issues = _load(args.issues)
        covered = _open_pr_closing_issue_numbers(pull_requests)
        open_review_count, stale_review_count = _review_issue_counts(issues, covered)
        existing_ids = _existing_task_ids(issues)
        candidate_ids = [
            item.get("id") for item in report.get("candidates", [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        ] if isinstance(report, dict) else []
        duplicate_count = sum(task_id in existing_ids for task_id in candidate_ids)
        remaining_capacity = max(0, MAX_OPEN_REVIEW_ISSUES - open_review_count)
        drafts = build_issue_drafts(report, issues, pull_requests)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(drafts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"AUTONOMOUS_TASK_ISSUE_DRAFTS_BLOCKED: {type(exc).__name__}: {exc}")
        return 2
    if report.get("status") == "NO_SAFE_CANDIDATE":
        status = "NO_SAFE_CANDIDATE"
    elif remaining_capacity == 0:
        status = "REVIEW_BACKLOG_FULL"
    elif drafts:
        status = "DRAFTS_READY"
    elif candidate_ids and duplicate_count == len(candidate_ids):
        status = "ALL_CANDIDATES_ALREADY_ISSUED"
    else:
        status = "NO_ELIGIBLE_DRAFTS"
    print(json.dumps({
        "status": status,
        "candidate_count": len(candidate_ids),
        "open_review_issue_count": open_review_count,
        "stale_review_issue_count": stale_review_count,
        "stale_review_issue_age_days": REVIEW_ISSUE_STALE_AFTER_DAYS,
        "review_issue_limit": MAX_OPEN_REVIEW_ISSUES,
        "remaining_capacity": remaining_capacity,
        "already_issued_candidate_count": duplicate_count,
        "draft_count": len(drafts),
        "task_ids": [row["task_id"] for row in drafts],
        "execution_approval_granted": False,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Resolve one trusted same-repository PR for a completed workflow_run.

The workflow_run payload may omit pull_requests. In that case, resolve by the
upstream commit SHA and reject ambiguous, forked, unrelated, or closed PRs.
"""
from __future__ import annotations

import json
import re
import sys
from typing import Any


def select_pr_number(
    pull_requests: Any,
    *,
    expected_sha: str,
    repository: str,
) -> int | None:
    """Return a PR number only when exactly one trusted PR matches."""
    if (
        not isinstance(expected_sha, str)
        or re.fullmatch(r"[0-9a-f]{40}", expected_sha) is None
        or not isinstance(repository, str)
        or re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) is None
        or not isinstance(pull_requests, list)
    ):
        return None

    matches = []
    for item in pull_requests:
        if not isinstance(item, dict):
            continue
        head = item.get("head")
        base = item.get("base")
        head_repo = head.get("repo") if isinstance(head, dict) else None
        base_repo = base.get("repo") if isinstance(base, dict) else None
        if not isinstance(head_repo, dict) or not isinstance(base_repo, dict):
            continue
        state = item.get("state")
        merged_at = item.get("merged_at")
        if not (
            head.get("sha") == expected_sha
            and base.get("ref") == "main"
            and head_repo.get("full_name") == repository
            and base_repo.get("full_name") == repository
            and (state == "open" or isinstance(merged_at, str) and bool(merged_at.strip()))
        ):
            continue
        number = item.get("number")
        if isinstance(number, int) and not isinstance(number, bool) and number > 0:
            matches.append(number)

    return matches[0] if len(matches) == 1 else None


def main() -> int:
    if len(sys.argv) != 3:
        return 2
    expected_sha, repository = sys.argv[1:]
    try:
        payload = json.load(sys.stdin)
    except (ValueError, TypeError):
        return 2
    number = select_pr_number(
        payload,
        expected_sha=expected_sha,
        repository=repository,
    )
    if number is None:
        return 1
    print(number)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

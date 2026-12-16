"""Validate a dispatched REA candidate against its originating Loop run.

Candidate refs support the legacy rea-candidate/<source_run_id> form and
per-worker rea-candidate/<source_run_id>/<task_id> form. The source workflow
must be the trusted distributed Loop on main, and the candidate commit's
direct parent must equal that run's immutable base SHA.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

LOOP_WORKFLOW_PATH = ".github/workflows/distributed-autonomous-loop.yml"
ALLOWED_SOURCE_EVENTS = frozenset({"workflow_dispatch", "issue_comment"})
SHA_RE = re.compile(r"[0-9a-f]{40}")
BRANCH_RE = re.compile(
    r"rea-candidate/([1-9][0-9]{0,19})(?:/([a-z0-9][a-z0-9._-]{2,99}))?"
)


def resolve_candidate_dispatch_base(
    source_run: object,
    *,
    repository: str,
    branch: str,
    candidate_sha: str,
    parent_sha: str,
) -> str:
    """Return the trusted base SHA or reject an unbound candidate dispatch."""
    match = re.fullmatch(BRANCH_RE, branch) if isinstance(branch, str) else None
    if match is None:
        raise ValueError("candidate_branch_invalid")
    if not isinstance(candidate_sha, str) or not SHA_RE.fullmatch(candidate_sha):
        raise ValueError("candidate_sha_invalid")
    if not isinstance(parent_sha, str) or not SHA_RE.fullmatch(parent_sha):
        raise ValueError("candidate_parent_sha_invalid")
    if not isinstance(repository, str) or not repository.strip():
        raise ValueError("repository_invalid")
    if not isinstance(source_run, dict):
        raise ValueError("source_run_metadata_invalid")
    source_id = int(match.group(1))
    if type(source_run.get("id")) is not int or source_run["id"] != source_id:
        raise ValueError("source_run_id_mismatch")
    repo = source_run.get("repository")
    if not isinstance(repo, dict) or repo.get("full_name") != repository:
        raise ValueError("source_run_repository_mismatch")
    if source_run.get("path") != LOOP_WORKFLOW_PATH:
        raise ValueError("source_run_workflow_mismatch")
    if source_run.get("head_branch") != "main":
        raise ValueError("source_run_branch_mismatch")
    if source_run.get("event") not in ALLOWED_SOURCE_EVENTS:
        raise ValueError("source_run_event_not_allowed")
    source_sha = source_run.get("head_sha")
    if not isinstance(source_sha, str) or not SHA_RE.fullmatch(source_sha):
        raise ValueError("source_run_base_sha_invalid")
    status = source_run.get("status")
    conclusion = source_run.get("conclusion")
    if status == "in_progress":
        if conclusion not in (None, ""):
            raise ValueError("source_run_in_progress_conclusion_invalid")
    elif status == "completed":
        if conclusion != "success":
            raise ValueError("source_run_not_successful")
    else:
        raise ValueError("source_run_not_active_or_successful")
    if parent_sha != source_sha:
        raise ValueError("candidate_parent_source_sha_mismatch")
    return source_sha


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--candidate-sha", required=True)
    parser.add_argument("--parent-sha", required=True)
    args = parser.parse_args()
    try:
        metadata = json.loads(Path(args.metadata).read_text(encoding="utf-8"))
        base_sha = resolve_candidate_dispatch_base(
            metadata,
            repository=args.repository,
            branch=args.branch,
            candidate_sha=args.candidate_sha,
            parent_sha=args.parent_sha,
        )
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "source_run_metadata_unreadable"
        raise SystemExit(reason) from None
    print(base_sha)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

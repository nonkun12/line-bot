"""Validate three independent GitHub Actions child-worker run identities."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Iterable


class IndependentWorkerRunError(ValueError):
    """The child workflow runs do not prove three independent workers."""


_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_RUN_ID = re.compile(r"^[1-9][0-9]{0,19}$")
_WORKFLOW_PATH = ".github/workflows/orca-independent-worker.yml"


def validate_three_child_runs(
    runs: Iterable[dict[str, Any]], *,
    repository: str,
    workflow_id: int,
    expected_sha: str,
    expected_branch: str,
    task_ids: Iterable[str],
) -> list[dict[str, Any]]:
    """Validate records fetched from the GitHub Actions Runs API, not self-reported IDs."""
    expected_tasks = list(task_ids)
    if (not isinstance(repository, str) or not re.fullmatch(r"[^/]+/[^/]+", repository)
            or type(workflow_id) is not int or workflow_id <= 0
            or not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_sha)
            or not isinstance(expected_branch, str) or not expected_branch
            or len(expected_tasks) != 3 or len(set(expected_tasks)) != 3
            or any(not isinstance(task, str) or not _TASK_ID.fullmatch(task) for task in expected_tasks)):
        raise IndependentWorkerRunError("independent_worker_expected_identity_invalid")

    rows = list(runs)
    if len(rows) != 3 or any(not isinstance(row, dict) for row in rows):
        raise IndependentWorkerRunError("independent_worker_run_count_invalid")

    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_tasks: set[str] = set()
    for row in rows:
        raw_id = row.get("id")
        run_id = str(raw_id) if type(raw_id) is int or isinstance(raw_id, str) else ""
        attempt = row.get("run_attempt")
        display_title = row.get("display_title")
        task_id = display_title[len("ASDI Worker: "):] if isinstance(display_title, str) and display_title.startswith("ASDI Worker: ") else ""
        repository_row = row.get("repository")
        head_repository = row.get("head_repository")
        if (not _RUN_ID.fullmatch(run_id) or run_id in seen_ids
                or type(attempt) is not int or attempt < 1):
            raise IndependentWorkerRunError("independent_worker_run_identity_invalid")
        if (row.get("workflow_id") != workflow_id
                or row.get("path") != _WORKFLOW_PATH
                or row.get("event") != "workflow_dispatch"
                or row.get("status") != "completed"
                or row.get("conclusion") not in {"success", "failure"}
                or row.get("head_sha") != expected_sha
                or row.get("head_branch") != expected_branch
                or not isinstance(repository_row, dict)
                or repository_row.get("full_name") != repository
                or not isinstance(head_repository, dict)
                or head_repository.get("full_name") != repository):
            raise IndependentWorkerRunError("independent_worker_run_metadata_mismatch")
        if task_id not in expected_tasks or task_id in seen_tasks:
            raise IndependentWorkerRunError("independent_worker_task_binding_invalid")
        seen_ids.add(run_id)
        seen_tasks.add(task_id)
        normalized.append({
            "task_id": task_id,
            "run_id": run_id,
            "run_attempt": attempt,
            "workflow_id": workflow_id,
            "workflow_path": _WORKFLOW_PATH,
            "repository": repository,
            "event": "workflow_dispatch",
            "head_sha": expected_sha,
            "head_branch": expected_branch,
            "status": "completed",
            "conclusion": row["conclusion"],
        })

    if seen_tasks != set(expected_tasks) or len(seen_ids) != 3:
        raise IndependentWorkerRunError("independent_worker_task_run_set_incomplete")
    return sorted(normalized, key=lambda item: item["task_id"])


def fetch_and_validate_manifest(
    *, repository: str, manifest_path: Path, expected_sha: str,
    expected_branch: str, token: str | None = None,
) -> list[dict[str, Any]]:
    """Re-fetch every child run from GitHub; never trust IDs from the artifact alone."""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    task_ids = manifest.get("task_ids") if isinstance(manifest, dict) else None
    run_ids = manifest.get("worker_run_ids") if isinstance(manifest, dict) else None
    if (not isinstance(task_ids, list) or not isinstance(run_ids, list)
            or len(task_ids) != 3 or len(run_ids) != 3
            or any(not isinstance(value, str) or not _RUN_ID.fullmatch(value) for value in run_ids)):
        raise IndependentWorkerRunError("independent_worker_manifest_identity_invalid")
    env = dict(os.environ)
    if token:
        env["GH_TOKEN"] = token
    if not env.get("GH_TOKEN") and not env.get("GITHUB_TOKEN"):
        raise IndependentWorkerRunError("independent_worker_github_token_missing")

    def gh_json(endpoint: str) -> dict[str, Any]:
        try:
            result = subprocess.run(
                ["gh", "api", endpoint], capture_output=True, text=True,
                check=False, timeout=45, env=env,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise IndependentWorkerRunError("independent_worker_github_api_unavailable") from None
        if result.returncode:
            raise IndependentWorkerRunError("independent_worker_github_api_request_failed")
        try:
            value = json.loads(result.stdout)
        except json.JSONDecodeError:
            raise IndependentWorkerRunError("independent_worker_github_api_json_invalid") from None
        if not isinstance(value, dict):
            raise IndependentWorkerRunError("independent_worker_github_api_shape_invalid")
        return value

    workflow = gh_json(f"repos/{repository}/actions/workflows/orca-independent-worker.yml")
    workflow_id = workflow.get("id")
    if workflow.get("path") != _WORKFLOW_PATH or type(workflow_id) is not int or workflow_id <= 0:
        raise IndependentWorkerRunError("independent_worker_workflow_identity_invalid")
    rows = [gh_json(f"repos/{repository}/actions/runs/{run_id}") for run_id in run_ids]
    validated = validate_three_child_runs(
        rows, repository=repository, workflow_id=workflow_id,
        expected_sha=expected_sha, expected_branch=expected_branch, task_ids=task_ids,
    )
    if sorted(item["run_id"] for item in validated) != sorted(run_ids):
        raise IndependentWorkerRunError("independent_worker_manifest_run_ids_mismatch")
    return validated


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--expected-sha", required=True)
    parser.add_argument("--expected-branch", required=True)
    parser.add_argument("--github-token")
    args = parser.parse_args()
    rows = fetch_and_validate_manifest(
        repository=args.repository, manifest_path=args.manifest,
        expected_sha=args.expected_sha, expected_branch=args.expected_branch,
        token=args.github_token,
    )
    print("ORCA_INDEPENDENT_CHILD_RUNS_VERIFIED=" + ",".join(row["run_id"] for row in rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Authenticate Recovery AI source-run provenance against GitHub Actions metadata.

This module is intentionally read-only. Missing, malformed, or mismatched metadata
must prevent candidate generation; it never grants retry or execution authority.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class SourceRunProvenanceError(ValueError):
    """The declared source run cannot be authenticated."""


def verify_source_run_metadata(
    metadata: dict[str, Any], *, repository: str, run_id: str,
    run_attempt: int, workflow_path: str,
) -> dict[str, str]:
    """Return a minimal attestation only when every GitHub run field matches."""
    if (
        not isinstance(metadata, dict)
        or not isinstance(repository, str) or not re.fullmatch(r"[^/]+/[^/]+", repository)
        or not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
        or type(run_attempt) is not int or not 1 <= run_attempt <= 9999
        or workflow_path not in {
            ".github/workflows/distributed-autonomous-loop.yml",
            ".github/workflows/orca-three-worker-goal-runtime.yml",
        }
    ):
        raise SourceRunProvenanceError("source_run_expected_identity_invalid")

    actual_repo = metadata.get("repository")
    if isinstance(actual_repo, dict):
        actual_repo = actual_repo.get("full_name")
    workflow = metadata.get("path")
    actual_id = metadata.get("id")
    actual_attempt = metadata.get("run_attempt")
    head_sha = metadata.get("head_sha")
    status = metadata.get("status")
    if (
        str(actual_id) != run_id
        or actual_attempt != run_attempt
        or actual_repo != repository
        or workflow != workflow_path
        or status != "completed"
        or not isinstance(head_sha, str)
        or not re.fullmatch(r"[0-9a-f]{40}", head_sha)
    ):
        raise SourceRunProvenanceError("source_run_github_metadata_mismatch")
    return {
        "repository": repository,
        "run_id": run_id,
        "run_attempt": str(run_attempt),
        "workflow": workflow_path,
        "head_sha": head_sha,
        "status": "completed",
    }


def fetch_and_verify_source_run(
    *, token: str, repository: str, run_id: str, run_attempt: int,
    workflow_path: str, opener=urlopen,
) -> dict[str, str]:
    """Fetch one run from GitHub REST and fail closed on any transport/API error."""
    if not isinstance(token, str) or not token.strip():
        raise SourceRunProvenanceError("source_run_github_token_missing")
    url = f"https://api.github.com/repos/{repository}/actions/runs/{run_id}"
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "orca-recovery-provenance-gate",
    })
    try:
        with opener(request, timeout=10) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise SourceRunProvenanceError("source_run_github_response_too_large")
        metadata = json.loads(raw.decode("utf-8"))
    except SourceRunProvenanceError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError):
        raise SourceRunProvenanceError("source_run_github_metadata_unavailable") from None
    return verify_source_run_metadata(
        metadata, repository=repository, run_id=run_id,
        run_attempt=run_attempt, workflow_path=workflow_path,
    )

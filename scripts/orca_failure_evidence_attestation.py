"""Verify ORCA worker failure provenance against GitHub and its immutable artifact.

This verifier is read-only. It does not mutate queues, clear Recovery AI HOLD,
or authorize retry, execution, patch, merge, or deployment.
"""
from __future__ import annotations

import io
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Any, Callable

_RUN = re.compile(r"[1-9][0-9]{0,19}")
_SHA = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_WORKER = re.compile(r"([1-9][0-9]{0,19}):([1-3])")
_ARTIFACT_FILE = "orca-multi-lease-results.json"


class SourceFailureAttestationError(ValueError):
    """Source run or worker artifact cannot be authenticated."""


def _request_json(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "line-bot-orca-attestation",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            value = json.loads(response.read().decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError, urllib.error.URLError):
        raise SourceFailureAttestationError("github_source_api_unavailable") from None
    if not isinstance(value, dict):
        raise SourceFailureAttestationError("github_source_api_shape_invalid")
    return value


def _request_bytes(url: str, token: str) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "line-bot-orca-attestation",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except (OSError, urllib.error.URLError):
        raise SourceFailureAttestationError("github_source_artifact_unavailable") from None


def _artifact_result(archive: bytes) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            names = [name for name in bundle.namelist() if not name.endswith("/")]
            if names != [_ARTIFACT_FILE]:
                raise SourceFailureAttestationError("source_artifact_file_set_invalid")
            raw = bundle.read(_ARTIFACT_FILE)
        value = json.loads(raw.decode("utf-8"))
    except SourceFailureAttestationError:
        raise
    except (OSError, KeyError, UnicodeError, json.JSONDecodeError, zipfile.BadZipFile):
        raise SourceFailureAttestationError("source_artifact_unreadable") from None
    if not isinstance(value, dict):
        raise SourceFailureAttestationError("source_artifact_shape_invalid")
    return value


def verify_source_failure_attestation(
    *,
    repository: str,
    worker_run_id: str,
    task_id: str,
    base_sha: str,
    lease_id: str,
    queue_evidence_sha256: str,
    gh_token: str | None = None,
    source_workflow_path: str | None = None,
    expected_run_attempt: int | None = None,
    request_json: Callable[[str, str], dict[str, Any]] = _request_json,
    request_bytes: Callable[[str, str], bytes] = _request_bytes,
) -> dict[str, Any]:
    """Verify exact GitHub run metadata and the matching worker failure artifact."""
    token = (gh_token or "").strip()
    if not token:
        raise SourceFailureAttestationError("github_token_missing")
    if not isinstance(repository, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository
    ):
        raise SourceFailureAttestationError("source_repository_invalid")
    worker_match = _WORKER.fullmatch(worker_run_id) if isinstance(worker_run_id, str) else None
    if not worker_match:
        raise SourceFailureAttestationError("worker_run_id_invalid")
    run_id, worker_number = worker_match.groups()
    if not isinstance(task_id, str) or not task_id.strip():
        raise SourceFailureAttestationError("source_task_id_invalid")
    if not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha):
        raise SourceFailureAttestationError("source_run_sha_invalid")
    if not isinstance(lease_id, str) or not _HEX64.fullmatch(lease_id):
        raise SourceFailureAttestationError("source_lease_id_invalid")
    if not isinstance(queue_evidence_sha256, str) or not _HEX64.fullmatch(queue_evidence_sha256):
        raise SourceFailureAttestationError("queue_evidence_digest_invalid")
    if source_workflow_path is not None and source_workflow_path not in {
        ".github/workflows/distributed-autonomous-loop.yml",
        ".github/workflows/orca-three-worker-goal-runtime.yml",
    }:
        raise SourceFailureAttestationError("source_workflow_path_invalid")

    api = "https://api.github.com"
    encoded_repo = urllib.parse.quote(repository, safe="/")
    run = request_json(f"{api}/repos/{encoded_repo}/actions/runs/{run_id}", token)
    repo_row = run.get("repository")
    actual_repository = repo_row.get("full_name") if isinstance(repo_row, dict) else None
    actual_workflow = run.get("path")
    actual_attempt = run.get("run_attempt")
    actual_sha = run.get("head_sha")
    if (
        run.get("id") != int(run_id)
        or actual_repository != repository
        or actual_workflow not in {
            ".github/workflows/distributed-autonomous-loop.yml",
            ".github/workflows/orca-three-worker-goal-runtime.yml",
        }
        or (source_workflow_path is not None and actual_workflow != source_workflow_path)
        or type(actual_attempt) is not int or actual_attempt < 1
        or (expected_run_attempt is not None and actual_attempt != expected_run_attempt)
        or actual_sha != base_sha
    ):
        raise SourceFailureAttestationError("attestation_source_identity_mismatch")

    artifacts = request_json(
        f"{api}/repos/{encoded_repo}/actions/runs/{run_id}/artifacts", token
    )
    rows = artifacts.get("artifacts")
    expected_name = f"orca-three-worker-results-{run_id}-{actual_attempt}"
    matches = [
        row for row in rows
        if isinstance(row, dict) and row.get("name") == expected_name
        and row.get("expired") is False
    ] if isinstance(rows, list) else []
    if len(matches) != 1:
        raise SourceFailureAttestationError("source_artifact_missing_or_ambiguous")
    artifact = matches[0]
    download_url = artifact.get("archive_download_url")
    if not isinstance(download_url, str) or not download_url.startswith(
        f"https://api.github.com/repos/{repository}/actions/artifacts/"
    ):
        raise SourceFailureAttestationError("source_artifact_url_invalid")
    evidence = _artifact_result(request_bytes(download_url, token))
    workers = evidence.get("workers")
    worker = workers.get(task_id) if isinstance(workers, dict) else None
    if (
        evidence.get("claimed") != 3
        or evidence.get("execution_authorized") is not False
        or evidence.get("patch_authorized") is not False
        or evidence.get("merge_deploy_authorized") is not False
        or not isinstance(worker, dict)
        or worker.get("status") != "FAILED"
        or worker.get("lease_id") != lease_id
    ):
        raise SourceFailureAttestationError("source_worker_failure_evidence_mismatch")

    return {
        "source_repository": repository,
        "source_run_id": int(run_id),
        "source_run_attempt": actual_attempt,
        "source_run_sha": actual_sha,
        "source_workflow_path": actual_workflow,
        "artifact_id": artifact.get("id"),
        "artifact_name": expected_name,
        "task_ids": sorted(workers),
        "task_id": task_id,
        "worker_number": int(worker_number),
        "lease_id": lease_id,
        "queue_evidence_sha256": queue_evidence_sha256,
        "worker_status": "FAILED",
        "retry_authorized": False,
        "dispatch_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }

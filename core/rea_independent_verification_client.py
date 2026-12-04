"""Read a SHA-matched independent REA receipt from GitHub Actions.

This is read-only. Missing credentials, API errors, stale artifacts, mismatched
run identity, or malformed archives return no evidence and never grant authority.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit
import zipfile
from typing import Any

from core.rea_independent_verification import (
    REPOSITORY,
    WORKFLOW_PATH,
    evaluate_independent_verification_receipt,
)

MAX_ARCHIVE_BYTES = 2 * 1024 * 1024
MAX_RECEIPT_BYTES = 64 * 1024


class _SafeHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_parts = urlsplit(req.full_url)
        new_parts = urlsplit(newurl)
        if new_parts.scheme != "https":
            raise urllib.error.HTTPError(newurl, code, "non_https_redirect", headers, fp)
        forwarded = dict(req.headers)
        if old_parts.netloc.lower() != new_parts.netloc.lower():
            forwarded = {
                key: value for key, value in forwarded.items()
                if key.lower() not in {"authorization", "proxy-authorization"}
            }
        return urllib.request.Request(newurl, headers=forwarded, method="GET")


def _get(url: str, token: str, *, api: bool = True) -> bytes:
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "line-bot-rea-verifier"}
    if api:
        headers["Accept"] = "application/vnd.github+json"
        headers["X-GitHub-Api-Version"] = "2022-11-28"
    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_SafeHTTPSRedirectHandler())
    with opener.open(request, timeout=15) as response:
        data = response.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("response_size_limit")
    return data


def _api_url(api_url: str, path: str) -> str:
    return api_url.rstrip("/") + "/repos/" + REPOSITORY + path


def load_independent_verification_for_sha(
    expected_sha: str,
    *,
    token: str | None = None,
    repository: str = REPOSITORY,
    api_url: str | None = None,
    expected_run_id: int | None = None,
    expected_branch: str | None = None,
    dispatched_after: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return a receipt only for the exact verifier run dispatched for this candidate.

    A SHA alone is not a dispatch identity: the same commit can have older or
    unrelated verifier runs. Callers must provide the run ID returned by the
    current dispatch. Optional branch/time constraints further bind that run.
    Missing dispatch identity fails closed and never falls back to newest-by-SHA.
    """
    if repository != REPOSITORY:
        return None, None
    if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_sha):
        return None, None
    if type(expected_run_id) is not int or expected_run_id <= 0:
        return None, None
    if expected_branch is not None and (
        not isinstance(expected_branch, str)
        or not expected_branch.startswith(("line-dev/", "rea-candidate/"))
        or expected_branch.strip() != expected_branch
    ):
        return None, None
    if dispatched_after is not None and not isinstance(dispatched_after, str):
        return None, None
    auth = token or os.environ.get("GITHUB_TOKEN", "")
    if not auth:
        return None, None
    base_url = (api_url or os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
    try:
        query = urllib.parse.urlencode({"head_sha": expected_sha, "per_page": 100})
        runs_data = json.loads(_get(_api_url(base_url, "/actions/runs?" + query), auth))
        runs = runs_data.get("workflow_runs", []) if isinstance(runs_data, dict) else []
        candidates = [
            item for item in runs
            if isinstance(item, dict)
            and item.get("id") == expected_run_id
            and item.get("path") == WORKFLOW_PATH
            and item.get("head_sha") == expected_sha
            and (expected_branch is None or item.get("head_branch") == expected_branch)
            and (dispatched_after is None or (
                isinstance(item.get("created_at"), str)
                and item.get("created_at") >= dispatched_after
            ))
        ]
        if len(candidates) != 1:
            return None, None
        listed = candidates[0]
        run_id = listed.get("id")
        if type(run_id) is not int or run_id != expected_run_id:
            return None, None

        metadata = json.loads(_get(_api_url(base_url, f"/actions/runs/{run_id}"), auth))
        if not isinstance(metadata, dict):
            return None, None
        if metadata.get("id") != run_id or metadata.get("head_sha") != expected_sha:
            return None, None
        if metadata.get("path") != WORKFLOW_PATH:
            return None, None
        if metadata.get("id") != expected_run_id:
            return None, None
        if expected_branch is not None and metadata.get("head_branch") != expected_branch:
            return None, None
        if dispatched_after is not None and (
            not isinstance(metadata.get("created_at"), str)
            or metadata.get("created_at") < dispatched_after
        ):
            return None, None
        if metadata.get("status") != "completed" or metadata.get("conclusion") != "success":
            return {}, metadata

        artifacts_data = json.loads(_get(_api_url(base_url, f"/actions/runs/{run_id}/artifacts?per_page=100"), auth))
        artifacts = artifacts_data.get("artifacts", []) if isinstance(artifacts_data, dict) else []
        artifact_name = f"rea-independent-verification-{run_id}"
        matching = [
            item for item in artifacts
            if isinstance(item, dict)
            and item.get("name") == artifact_name
            and item.get("expired") is False
            and isinstance(item.get("archive_download_url"), str)
            and isinstance(item.get("workflow_run"), dict)
            and item["workflow_run"].get("id") == run_id
            and item["workflow_run"].get("head_sha") == expected_sha
        ]
        if len(matching) != 1:
            return None, metadata
        artifact = matching[0]
        archive = _get(artifact["archive_download_url"], auth, api=False)
        digest = artifact.get("digest")
        if isinstance(digest, str) and digest.startswith("sha256:"):
            if hashlib.sha256(archive).hexdigest() != digest.split(":", 1)[1]:
                return None, metadata

        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            allowed_names = {
                "rea-independent-verification.json",
                "rea-diff-scan.json",
            }
            names = [item.filename for item in bundle.infolist() if not item.is_dir()]
            # Require exactly one of each expected file. Reject duplicates,
            # path-prefixed entries, and all unexpected content.
            if len(names) != 2 or set(names) != allowed_names:
                return None, metadata
            if any(name.count("/") or name.count("\\\\") for name in names):
                return None, metadata
            receipt_info = bundle.getinfo("rea-independent-verification.json")
            scan_info = bundle.getinfo("rea-diff-scan.json")
            if receipt_info.file_size > MAX_RECEIPT_BYTES or scan_info.file_size > MAX_RECEIPT_BYTES:
                return None, metadata
            receipt = json.loads(bundle.read(receipt_info).decode("utf-8"))
            diff_scan = json.loads(bundle.read(scan_info).decode("utf-8"))
        if not isinstance(receipt, dict) or not isinstance(diff_scan, dict):
            return None, metadata
        # Bind the scanner report to the exact receipt and trusted run.
        if (
            diff_scan.get("schema_version") != 1
            or diff_scan.get("scanner") != "rea-readonly-diff"
            or diff_scan.get("complete") is not True
            or diff_scan.get("target_sha") != expected_sha
            or diff_scan.get("base_sha") != receipt.get("base_sha")
            or not isinstance(diff_scan.get("diff_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", diff_scan["diff_sha256"])
            or receipt.get("rea_diff_sha256") != diff_scan.get("diff_sha256")
            or receipt.get("rea_finding_count") != diff_scan.get("findings_count")
            or not isinstance(diff_scan.get("findings"), list)
            or len(diff_scan["findings"]) != diff_scan.get("findings_count")
        ):
            return None, metadata
        findings = diff_scan["findings"]
        if any(not isinstance(item, dict) for item in findings):
            return None, metadata
        severities = [item.get("severity") for item in findings]
        if any(value not in {"LOW", "MEDIUM", "HIGH", "CRITICAL"} for value in severities):
            return None, metadata
        expected_risk = (
            "CRITICAL" if "CRITICAL" in severities else
            "HIGH" if "HIGH" in severities else
            "MEDIUM" if "MEDIUM" in severities else "LOW"
        )
        if receipt.get("risk") != expected_risk or diff_scan.get("status") not in {"PASS", "FINDINGS"}:
            return None, metadata
        evaluated = evaluate_independent_verification_receipt(
            receipt, metadata, expected_sha=expected_sha
        )
        if evaluated.get("tests") not in {"PASS", "FAIL", "NOT_RUN"}:
            return None, metadata
        return receipt, metadata
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError,
            urllib.error.URLError, zipfile.BadZipFile):
        return None, None


__all__ = ["load_independent_verification_for_sha"]

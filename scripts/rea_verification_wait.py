"""Wait for the exact dispatched REA verifier and record evidence without clearing HOLD.

This helper is intentionally observational: a passing receipt is recorded as
VERIFIED_PENDING_REVIEW. It never changes task completion, Recovery AI state,
STOP/HOLD, approval, merge, or deployment authority.
"""
from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from core.rea_independent_verification import REPOSITORY, WORKFLOW_PATH
from core.rea_independent_verification_client import load_independent_verification_for_sha


def _api_get(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "line-bot-rea-verification-wait",
        },
        method="GET",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        value = json.loads(response.read(1024 * 1024).decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("github_api_response_invalid")
    return value


def wait_for_verifier(
    *,
    expected_sha: str,
    expected_branch: str,
    dispatched_after: str,
    token: str,
    repository: str = REPOSITORY,
    timeout_seconds: int = 600,
    poll_seconds: int = 10,
) -> dict[str, Any]:
    """Wait a bounded period for one run bound to this SHA/branch/dispatch time."""
    import re

    if repository != REPOSITORY:
        raise ValueError("repository_not_allowed")
    if not re.fullmatch(r"[0-9a-f]{40}", expected_sha):
        raise ValueError("candidate_sha_invalid")
    if not expected_branch.startswith("rea-candidate/"):
        raise ValueError("candidate_branch_not_allowed")
    if not token or timeout_seconds < 1 or timeout_seconds > 900:
        raise ValueError("wait_configuration_invalid")

    base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    query = urllib.parse.urlencode({"branch": expected_branch, "event": "workflow_dispatch", "per_page": 100})
    deadline = time.monotonic() + timeout_seconds
    selected: dict[str, Any] | None = None

    while time.monotonic() < deadline:
        data = _api_get(
            f"{base}/repos/{repository}/actions/workflows/rea-independent-verification.yml/runs?{query}",
            token,
        )
        runs = data.get("workflow_runs", [])
        matches = [
            item for item in runs
            if isinstance(item, dict)
            and item.get("path") == WORKFLOW_PATH
            and item.get("head_sha") == expected_sha
            and item.get("head_branch") == expected_branch
            and item.get("event") == "workflow_dispatch"
            and isinstance(item.get("created_at"), str)
            and item["created_at"] >= dispatched_after
            and type(item.get("id")) is int
        ]
        if len(matches) > 1:
            return {"status": "BLOCKED", "reason_code": "ambiguous_verifier_runs"}
        if len(matches) == 1:
            selected = matches[0]
            break
        time.sleep(min(poll_seconds, max(0, deadline - time.monotonic())))

    if selected is None:
        return {"status": "BLOCKED", "reason_code": "verifier_run_discovery_timeout"}

    run_id = selected["id"]
    while time.monotonic() < deadline:
        metadata = _api_get(f"{base}/repos/{repository}/actions/runs/{run_id}", token)
        if (
            metadata.get("id") != run_id
            or metadata.get("path") != WORKFLOW_PATH
            or metadata.get("head_sha") != expected_sha
            or metadata.get("head_branch") != expected_branch
            or metadata.get("event") != "workflow_dispatch"
            or not isinstance(metadata.get("created_at"), str)
            or metadata["created_at"] < dispatched_after
        ):
            return {"status": "BLOCKED", "reason_code": "verifier_run_identity_mismatch"}
        if metadata.get("status") == "completed":
            if metadata.get("conclusion") != "success":
                return {
                    "status": "BLOCKED",
                    "reason_code": "verifier_run_failed",
                    "verification_run_id": run_id,
                }
            receipt, trusted_metadata = load_independent_verification_for_sha(
                expected_sha,
                token=token,
                repository=repository,
                expected_run_id=run_id,
                expected_branch=expected_branch,
                dispatched_after=dispatched_after,
            )
            if not isinstance(receipt, dict) or not isinstance(trusted_metadata, dict):
                return {
                    "status": "BLOCKED",
                    "reason_code": "verified_receipt_missing_or_invalid",
                    "verification_run_id": run_id,
                }
            from core.rea_independent_verification import evaluate_independent_verification_receipt

            evaluated = evaluate_independent_verification_receipt(
                receipt, trusted_metadata, expected_sha=expected_sha
            )
            if evaluated.get("tests") != "PASS":
                return {
                    "status": "BLOCKED",
                    "reason_code": evaluated.get("reason_code", "independent_verification_not_passed"),
                    "verification_run_id": run_id,
                }
            return {
                "status": "VERIFIED_PENDING_REVIEW",
                "reason_code": "exact_sha_verification_passed_review_required",
                "candidate_sha": expected_sha,
                "candidate_branch": expected_branch,
                "verification_run_id": run_id,
                "base_sha": receipt.get("base_sha"),
                "test_outcome": receipt.get("test_outcome"),
                "identity_outcome": receipt.get("identity_outcome"),
                "risk": receipt.get("risk"),
                "rea_diff_sha256": receipt.get("rea_diff_sha256"),
                # Preserve the exact receipt and only the trusted metadata fields
                # required by the downstream REA evaluator. This is emitted only
                # after the verifier run is completed and independently validated.
                "independent_receipt": receipt,
                "independent_run_metadata": {
                    "id": trusted_metadata.get("id"),
                    "status": trusted_metadata.get("status"),
                    "conclusion": trusted_metadata.get("conclusion"),
                    "repository": trusted_metadata.get("repository"),
                    "path": trusted_metadata.get("path"),
                    "event": trusted_metadata.get("event"),
                    "head_branch": trusted_metadata.get("head_branch"),
                    "head_sha": trusted_metadata.get("head_sha"),
                    "created_at": trusted_metadata.get("created_at"),
                },
                "execution_authorized": False,
                "patch_authorized": False,
                "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
                "recovery_ai_resume_authorized": False,
            }
        time.sleep(min(poll_seconds, max(0, deadline - time.monotonic())))

    return {
        "status": "BLOCKED",
        "reason_code": "verifier_completion_timeout",
        "verification_run_id": run_id,
    }


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--dispatched-after", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--timeout-seconds", type=int, default=600)
    args = parser.parse_args()
    try:
        result = wait_for_verifier(
            expected_sha=args.sha,
            expected_branch=args.branch,
            dispatched_after=args.dispatched_after,
            token=os.environ.get("GH_TOKEN", ""),
            timeout_seconds=args.timeout_seconds,
        )
    except Exception as exc:
        # Preserve a machine-readable fail-closed record even when GitHub API,
        # receipt retrieval, or response parsing raises unexpectedly.
        result = {
            "status": "BLOCKED",
            "reason_code": "verifier_wait_error",
            "error_type": type(exc).__name__,
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
            "recovery_ai_resume_authorized": False,
        }
    destination = Path(args.output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    print("REA_VERIFICATION_RECONCILIATION=" + result["status"])
    print("REA_VERIFICATION_REASON=" + result["reason_code"])
    return 0 if result["status"] == "VERIFIED_PENDING_REVIEW" else 1


if __name__ == "__main__":
    raise SystemExit(main())

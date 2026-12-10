"""Read-only retrieval and validation of the latest run-bound Orca budget evidence."""
from __future__ import annotations

import io
import json
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone
from typing import Callable

from scripts.orca_budget_attestation import validate_attestation

WORKFLOW_ID = 447966139
MAX_ARTIFACT_BYTES = 1_000_000


class _SafeArtifactRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow HTTPS artifact redirects without forwarding GitHub credentials."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        source = urllib.parse.urlsplit(req.full_url)
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or not target.hostname:
            return None
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is None:
            return None
        if (source.hostname or "").lower() != target.hostname.lower():
            for header_map in (redirected.headers, redirected.unredirected_hdrs):
                for key in list(header_map):
                    if key.lower() == "authorization":
                        del header_map[key]
        return redirected


def _open_artifact_download(request, timeout):
    # GitHub's artifact API redirects to short-lived HTTPS object storage.
    # Never forward the GitHub bearer token to that different host.
    opener = urllib.request.build_opener(_SafeArtifactRedirectHandler())
    return opener.open(request, timeout=timeout)


class BudgetEvidenceError(ValueError):
    """Budget evidence is absent, stale, unsafe, or does not match this run."""


def _get_json(url: str, token: str, opener: Callable) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "orca-phase1-read-only-observer",
        },
        method="GET",
    )
    try:
        with opener(request, timeout=15) as response:
            raw = response.read(MAX_ARTIFACT_BYTES + 1)
        if len(raw) > MAX_ARTIFACT_BYTES:
            raise BudgetEvidenceError("budget_metadata_too_large")
        value = json.loads(raw.decode("utf-8"))
    except BudgetEvidenceError:
        raise
    except Exception:
        raise BudgetEvidenceError("budget_metadata_unavailable_or_invalid") from None
    if not isinstance(value, dict):
        raise BudgetEvidenceError("budget_metadata_invalid")
    return value


def _get_zip(url: str, token: str, opener: Callable) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "api.github.com":
        raise BudgetEvidenceError("budget_artifact_url_unsafe")
    request = urllib.request.Request(
        url,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "User-Agent": "orca-phase1-read-only-observer",
        },
        method="GET",
    )
    try:
        download_opener = _open_artifact_download if opener is urllib.request.urlopen else opener
        with download_opener(request, timeout=30) as response:
            raw = response.read(MAX_ARTIFACT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        # Keep diagnostics actionable without exposing response bodies, signed
        # redirect URLs, or credentials in the observer's public job log.
        raise BudgetEvidenceError(f"budget_artifact_download_http_{exc.code}") from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        reason_type = type(reason).__name__
        raise BudgetEvidenceError(
            f"budget_artifact_download_transport_{reason_type}"
        ) from None
    except Exception as exc:
        raise BudgetEvidenceError(
            f"budget_artifact_download_transport_{type(exc).__name__}"
        ) from None
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise BudgetEvidenceError("budget_artifact_too_large")
    return raw


def load_latest_budget_evidence(
    *,
    token: str,
    repository: str,
    expected_sha: str,
    opener: Callable = urllib.request.urlopen,
    now: datetime | None = None,
) -> dict:
    if not token or not repository or "/" not in repository or len(expected_sha) != 40:
        raise BudgetEvidenceError("budget_evidence_configuration_invalid")
    api = "https://api.github.com/repos/" + repository
    runs = _get_json(
        api + f"/actions/workflows/{WORKFLOW_ID}/runs?branch=main&status=success&per_page=20",
        token, opener,
    ).get("workflow_runs")
    if not isinstance(runs, list):
        raise BudgetEvidenceError("budget_attestation_run_list_invalid")

    # Only a successful dispatch for this exact repository commit can authorize
    # an evidence PASS. Never fall back to a different SHA or workflow.
    matching = [
        run for run in runs
        if isinstance(run, dict)
        and run.get("event") in {"workflow_dispatch", "push"}
        and run.get("head_branch") == "main"
        and run.get("head_sha") == expected_sha
        and run.get("status") == "completed"
        and run.get("conclusion") == "success"
        and isinstance(run.get("id"), int)
        and isinstance(run.get("run_attempt"), int)
    ]
    if not matching:
        raise BudgetEvidenceError("budget_attestation_for_current_sha_missing")
    run = max(matching, key=lambda item: item["id"])
    run_id, attempt = str(run["id"]), str(run["run_attempt"])

    artifacts = _get_json(api + f"/actions/runs/{run_id}/artifacts", token, opener).get("artifacts")
    if not isinstance(artifacts, list):
        raise BudgetEvidenceError("budget_artifact_list_invalid")
    expected_name = f"orca-budget-attestation-{run_id}-{attempt}"
    matches = [
        item for item in artifacts
        if isinstance(item, dict)
        and item.get("name") == expected_name
        and item.get("expired") is False
        and isinstance(item.get("id"), int)
        and isinstance(item.get("archive_download_url"), str)
        and isinstance(item.get("workflow_run"), dict)
        and item["workflow_run"].get("head_sha") == expected_sha
    ]
    if len(matches) != 1:
        raise BudgetEvidenceError("budget_artifact_missing_or_ambiguous")
    artifact = matches[0]
    try:
        expires = datetime.fromisoformat(artifact["expires_at"].replace("Z", "+00:00"))
        current = now or datetime.now(timezone.utc)
    except (KeyError, TypeError, ValueError):
        raise BudgetEvidenceError("budget_artifact_expiry_invalid") from None
    if current.tzinfo is None or expires.tzinfo is None or expires <= current:
        raise BudgetEvidenceError("budget_artifact_expired")

    archive = _get_zip(artifact["archive_download_url"], token, opener)
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            names = [name for name in bundle.namelist() if not name.endswith("/") and name.endswith(".json")]
            if len(names) != 1:
                raise BudgetEvidenceError("budget_artifact_payload_ambiguous")
            info = bundle.getinfo(names[0])
            if info.file_size > 64_000:
                raise BudgetEvidenceError("budget_artifact_payload_too_large")
            evidence = json.loads(bundle.read(info).decode("utf-8"))
    except BudgetEvidenceError:
        raise
    except Exception:
        raise BudgetEvidenceError("budget_artifact_archive_invalid") from None

    try:
        validated = validate_attestation(
            evidence,
            repository=repository,
            run_id=run_id,
            run_attempt=attempt,
            base_sha=expected_sha,
        )
    except Exception:
        raise BudgetEvidenceError("budget_attestation_validation_failed") from None
    return {
        "status": "VERIFIED",
        "run_id": run_id,
        "run_attempt": attempt,
        "base_sha": expected_sha,
        "artifact_id": artifact["id"],
        "expires_at": artifact["expires_at"],
        "attestation": validated,
    }

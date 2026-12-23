"""Dispatch and verify exactly three independent Orca child workflow runs.

This module is intentionally not wired into the parent workflow until the
child receipt attestation and parent reconciliation path are complete.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from scripts.orca_child_evidence_attestation import (
    ChildEvidenceAttestationError, verify_child_evidence_attestation,
)
from scripts.orca_child_worker_correlation import (
    ChildWorkerCorrelationError, resolve_three_child_runs,
)


class ChildDispatchError(RuntimeError):
    """Three child workflows could not be dispatched and verified exactly."""


def _api(
    *, token: str, repository: str, method: str, route: str,
    payload: dict[str, Any] | None = None, opener: Callable = urllib.request.urlopen,
) -> Any:
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(
        "https://api.github.com/repos/" + repository + route,
        data=body,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
        method=method,
    )
    try:
        with opener(request, timeout=20) as response:
            raw = response.read(2_000_000)
            if not raw:
                return None
            return json.loads(raw.decode("utf-8"))
    except (OSError, urllib.error.URLError, UnicodeError, json.JSONDecodeError):
        raise ChildDispatchError("child_workflow_api_unavailable") from None


def _candidate_runs(rows: Any, nonce: str) -> dict[str, list[dict[str, Any]]]:
    found = {"1": [], "2": [], "3": []}
    if not isinstance(rows, list):
        return found
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = row.get("display_title")
        if not isinstance(title, str):
            continue
        for slot in found:
            if title == f"Orca independent worker [{nonce}] slot={slot}":
                found[slot].append(row)
    return found


def dispatch_and_wait(
    *, env: dict[str, str] | None = None, opener: Callable = urllib.request.urlopen,
    sleep: Callable = time.sleep, monotonic: Callable = time.monotonic,
    timeout_seconds: int = 1800, poll_seconds: int = 5,
    runner: Callable = subprocess.run,
) -> dict[str, Any]:
    values = dict(os.environ if env is None else env)
    repository = values.get("GITHUB_REPOSITORY", "").strip()
    token = values.get("GH_TOKEN") or values.get("GITHUB_TOKEN")
    parent_id = values.get("GITHUB_RUN_ID", "").strip()
    attempt = values.get("GITHUB_RUN_ATTEMPT", "").strip()
    sha = values.get("GITHUB_SHA", "").strip()
    ref = values.get("GITHUB_REF", "").strip()
    if (repository != "nonkun12/line-bot" or not token
            or not re.fullmatch(r"[1-9][0-9]{0,19}", parent_id)
            or not re.fullmatch(r"[1-9][0-9]{0,5}", attempt)
            or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or ref != "refs/heads/main"
            or values.get("CONFIRM_THREE_WORKER_EXECUTION") != "true"):
        raise ChildDispatchError("parent_dispatch_identity_or_approval_invalid")

    nonce = secrets.token_hex(16)
    workflow = "orca-independent-worker.yml"
    dispatched = 0
    try:
        for slot in ("1", "2", "3"):
            _api(
                token=token, repository=repository, method="POST",
                route=f"/actions/workflows/{workflow}/dispatches",
                payload={
                    "ref": "main",
                    "inputs": {
                        "confirm_child_execution": "true",
                        "parent_run_id": parent_id,
                        "correlation_id": nonce,
                        "slot": slot,
                    },
                }, opener=opener,
            )
            dispatched += 1
        deadline = monotonic() + timeout_seconds
        while monotonic() < deadline:
            response = _api(
                token=token, repository=repository, method="GET",
                route="/actions/runs?branch=main&event=workflow_dispatch&per_page=100",
                opener=opener,
            )
            rows = response.get("workflow_runs") if isinstance(response, dict) else None
            candidates = _candidate_runs(rows, nonce)
            if any(len(candidates[slot]) > 1 for slot in candidates):
                raise ChildDispatchError("child_run_correlation_ambiguous")
            if all(len(candidates[slot]) == 1 for slot in candidates):
                chosen = [candidates[slot][0] for slot in ("1", "2", "3")]
                if all(row.get("status") == "completed" for row in chosen):
                    try:
                        proof = resolve_three_child_runs(
                            rows, correlation_id=nonce, repository=repository,
                            repository_id=int(values["GITHUB_REPOSITORY_ID"]),
                            expected_sha=sha, expected_ref=ref,
                            parent_run_id=parent_id,
                        )
                    except (KeyError, ValueError, ChildWorkerCorrelationError):
                        raise ChildDispatchError("child_run_proof_rejected") from None
                    verified_children = {}
                    with tempfile.TemporaryDirectory(prefix="orca-child-evidence-") as temp:
                        for slot, child in proof.items():
                            child_id = child["run_id"]
                            child_attempt = child["run_attempt"]
                            if not isinstance(child.get("run_started_at"), str) or not isinstance(child.get("updated_at"), str):
                                raise ChildDispatchError("child_run_timing_metadata_missing")
                            target = Path(temp) / slot
                            target.mkdir(parents=True, exist_ok=True)
                            artifact_name = f"orca-child-{child_id}-{child_attempt}"
                            downloaded = False
                            for download_attempt in range(3):
                                result = runner(
                                    ["gh", "run", "download", child_id, "--repo", repository,
                                     "--name", artifact_name, "--dir", str(target)],
                                    capture_output=True, text=True, check=False,
                                    timeout=180, env={**os.environ, "GH_TOKEN": token},
                                )
                                if result.returncode == 0:
                                    downloaded = True
                                    break
                                sleep(5 * (download_attempt + 1))
                            if not downloaded:
                                raise ChildDispatchError("child_evidence_artifact_download_failed")
                            archives = list(target.rglob("orca-child-evidence.tar.gz"))
                            if len(archives) != 1:
                                raise ChildDispatchError("child_evidence_archive_missing_or_ambiguous")
                            try:
                                evidence = verify_child_evidence_attestation(
                                    archives[0], repository=repository,
                                    repository_id=int(values["GITHUB_REPOSITORY_ID"]),
                                    child_run_id=child_id,
                                    child_run_attempt=child_attempt, child_sha=sha,
                                    parent_run_id=parent_id, correlation_id=nonce,
                                    slot=slot, started_at=child["run_started_at"],
                                    completed_at=child["updated_at"], token=token,
                                    runner=runner,
                                )
                            except ChildEvidenceAttestationError:
                                raise ChildDispatchError("child_evidence_attestation_rejected") from None
                            verified_children[slot] = {
                                **child, "task_id": evidence["task_id"],
                                "lease_id": evidence["lease_id"],
                                "worker_status": evidence["worker_status"],
                                "queue_receipt": evidence["queue_receipt"],
                                "worker_result": evidence["worker_result"],
                                "worker_receipt": evidence["worker_receipt"],
                                "recovery_ai_state": evidence["recovery_ai_state"],
                            }
                    task_ids = [row["task_id"] for row in verified_children.values()]
                    if len(set(task_ids)) != 3:
                        raise ChildDispatchError("child_task_identity_reused")
                    return {
                        "schema_version": 1, "correlation_id": nonce,
                        "parent_run_id": parent_id, "parent_run_attempt": int(attempt),
                        "head_sha": sha, "children": verified_children,
                    }
            sleep(poll_seconds)
        raise ChildDispatchError("child_runs_completion_timeout")
    except Exception:
        # A partial dispatch is never treated as a successful batch. Discover
        # and cancel only runs carrying this exact unpredictable correlation ID.
        try:
            response = _api(
                token=token, repository=repository, method="GET",
                route="/actions/runs?branch=main&event=workflow_dispatch&per_page=100",
                opener=opener,
            )
            rows = response.get("workflow_runs") if isinstance(response, dict) else None
            for slot_rows in _candidate_runs(rows, nonce).values():
                for row in slot_rows:
                    run_id = row.get("id")
                    if type(run_id) is int and run_id > 0 and row.get("status") != "completed":
                        _api(
                            token=token, repository=repository, method="POST",
                            route=f"/actions/runs/{run_id}/cancel", opener=opener,
                        )
        except Exception:
            pass
        raise


def main() -> int:
    try:
        batch = dispatch_and_wait()
        output = Path(os.environ.get(
            "ORCA_CHILD_BATCH_OUTPUT", "/tmp/orca-three-child-batch.json"
        ))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(batch, ensure_ascii=False, sort_keys=True, indent=2) + "\\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "status": "THREE_CHILD_RUNS_VERIFIED",
            "correlation_id": batch["correlation_id"],
            "child_run_ids": sorted(
                row["run_id"] for row in batch["children"].values()
            ),
            "task_ids": sorted(
                row["task_id"] for row in batch["children"].values()
            ),
            "signed_evidence_verified": True,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ChildDispatchError) else "child_dispatch_failed"
        print(json.dumps({
            "status": "BLOCKED", "reason_code": reason[:120],
            "workers_started": False, "execution_authorized": False,
            "patch_authorized": False, "merge_deploy_authorized": False,
        }, sort_keys=True))
        return 80


if __name__ == "__main__":
    raise SystemExit(main())

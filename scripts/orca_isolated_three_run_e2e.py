"""Evidence-only three-run GitHub Actions E2E; never touches production queues."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com"
WORKFLOW = ".github/workflows/orca-isolated-three-run-e2e.yml"
REPO = os.environ.get("GITHUB_REPOSITORY", "")
TOKEN = os.environ.get("GH_TOKEN", "")


class E2EError(RuntimeError):
    pass


def api(method: str, path: str, payload: dict | None = None) -> dict:
    if not TOKEN or not REPO:
        raise E2EError("github_api_context_missing")
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        API + f"/repos/{REPO}" + path, data=data, method=method,
        headers={
            "Authorization": "Bearer " + TOKEN,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read(2_000_000)
    except (OSError, urllib.error.URLError):
        raise E2EError("github_api_request_failed") from None
    if not raw:
        return {}
    try:
        value = json.loads(raw.decode())
    except (UnicodeError, ValueError):
        raise E2EError("github_api_response_invalid") from None
    if not isinstance(value, dict):
        raise E2EError("github_api_response_shape_invalid")
    return value


def child() -> None:
    parent_id = os.environ.get("ORCA_E2E_PARENT_RUN_ID", "")
    nonce = os.environ.get("ORCA_E2E_CORRELATION_ID", "")
    slot = os.environ.get("ORCA_E2E_SLOT", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    sha = os.environ.get("GITHUB_SHA", "")
    if (not re.fullmatch(r"[1-9][0-9]{0,19}", parent_id)
            or not re.fullmatch(r"[0-9a-f]{32}", nonce)
            or slot not in {"1", "2", "3"}
            or not re.fullmatch(r"[1-9][0-9]*", run_id)
            or not re.fullmatch(r"[1-9][0-9]*", attempt)
            or not re.fullmatch(r"[0-9a-f]{40}", sha)):
        raise E2EError("child_input_binding_invalid")
    parent = api("GET", f"/actions/runs/{parent_id}")
    if (str(parent.get("id")) != parent_id
            or parent.get("path") != WORKFLOW
            or parent.get("event") != "workflow_dispatch"
            or parent.get("head_branch") != "main"
            or parent.get("head_sha") != sha
            or parent.get("status") != "in_progress"):
        raise E2EError("parent_run_binding_invalid")
    manifest = {
        "schema_version": 1,
        "purpose": "isolated_evidence_only_three_run_e2e",
        "repository": REPO,
        "workflow_path": WORKFLOW,
        "parent_run_id": int(parent_id),
        "correlation_id": nonce,
        "slot": slot,
        "child_run_id": int(run_id),
        "run_attempt": int(attempt),
        "head_sha": sha,
        "production_queue_access": False,
        "recovery_ledger_access": False,
        "task_claimed": False,
        "task_executed": False,
        "patch_apply_authorized": False,
        "merge_authorized": False,
        "deploy_authorized": False,
    }
    Path("orca-isolated-e2e-manifest.json").write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps({"status": "ISOLATED_CHILD_EVIDENCE_CREATED",
                      "run_id": run_id, "slot": slot}, sort_keys=True))


def parent() -> None:
    parent_id = os.environ.get("GITHUB_RUN_ID", "")
    sha = os.environ.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[1-9][0-9]*", parent_id) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise E2EError("parent_identity_invalid")
    nonce = hashlib.sha256(f"{REPO}:{parent_id}:{sha}:{WORKFLOW}".encode()).hexdigest()[:32]
    for slot in ("1", "2", "3"):
        api("POST", "/actions/workflows/orca-isolated-three-run-e2e.yml/dispatches", {
            "ref": "main",
            "inputs": {
                "mode": "child", "correlation_id": nonce,
                "parent_run_id": parent_id, "slot": slot,
            },
        })
    deadline = time.monotonic() + 900
    found: dict[str, dict] = {}
    titles = {slot: f"Orca isolated E2E [{nonce}] mode=child slot={slot}"
              for slot in ("1", "2", "3")}
    while time.monotonic() < deadline:
        listing = api("GET", "/actions/runs?branch=main&event=workflow_dispatch&per_page=100")
        rows = listing.get("workflow_runs")
        if not isinstance(rows, list):
            raise E2EError("workflow_run_list_invalid")
        for row in rows:
            if not isinstance(row, dict) or row.get("display_title") not in titles.values():
                continue
            slot = next(key for key, title in titles.items() if title == row["display_title"])
            if slot in found:
                if found[slot].get("id") != row.get("id"):
                    raise E2EError("duplicate_child_run_for_slot")
                continue
            if (row.get("path") != WORKFLOW
                    or row.get("event") != "workflow_dispatch"
                    or row.get("head_branch") != "main"
                    or row.get("head_sha") != sha
                    or not isinstance(row.get("repository"), dict)
                    or row["repository"].get("full_name") != REPO):
                raise E2EError("child_run_metadata_binding_invalid")
            found[slot] = row
        if len(found) == 3:
            break
        time.sleep(5)
    if set(found) != {"1", "2", "3"}:
        raise E2EError("three_child_runs_not_observed")
    ids = [row.get("id") for row in found.values()]
    if (any(type(value) is not int or value <= 0 for value in ids)
            or len(set(ids)) != 3):
        raise E2EError("child_run_ids_not_three_unique_numeric")
    # Wait for each child to finish successfully and expose its exact artifact.
    for slot in ("1", "2", "3"):
        run = found[slot]
        run_id = run["id"]
        while time.monotonic() < deadline:
            current = api("GET", f"/actions/runs/{run_id}")
            if current.get("status") == "completed":
                if current.get("conclusion") != "success":
                    raise E2EError("child_run_not_successful")
                artifacts = api("GET", f"/actions/runs/{run_id}/artifacts").get("artifacts")
                expected = f"orca-isolated-e2e-{run_id}-{current.get('run_attempt')}"
                if not isinstance(artifacts, list) or not any(
                    isinstance(a, dict) and a.get("name") == expected
                    and a.get("expired") is False for a in artifacts
                ):
                    raise E2EError("child_evidence_artifact_missing")
                break
            time.sleep(5)
        else:
            raise E2EError("child_run_completion_timeout")
    print(json.dumps({
        "status": "THREE_ISOLATED_CHILD_RUNS_SUCCESS",
        "correlation_id": nonce,
        "child_run_ids": sorted(ids),
        "all_numeric_and_unique": True,
        "evidence_artifact_present_per_child": True,
        "production_queue_touched": False,
        "production_tasks_claimed": False,
        "patch_apply_authorized": False,
        "merge_deploy_authorized": False,
        "note": "Sigstore attestations are emitted by child jobs; independent verification remains a separate review gate.",
    }, sort_keys=True))


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2 or sys.argv[1] not in {"parent", "child"}:
            raise E2EError("mode_invalid")
        parent() if sys.argv[1] == "parent" else child()
    except Exception as exc:
        reason = str(exc) if isinstance(exc, E2EError) else "isolated_e2e_failed"
        print(json.dumps({"status": "HOLD", "reason_code": reason[:120],
                          "production_execution_authorized": False}, sort_keys=True))
        raise SystemExit(1)

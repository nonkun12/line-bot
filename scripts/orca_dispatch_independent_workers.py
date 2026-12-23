"""Dispatch and verify exactly three independent Orca child workflow runs.

The parent dispatches three child workflows, atomically claims tasks for their
real run IDs, and verifies each OIDC-attested evidence archive before
reconciling the batch.
"""
from __future__ import annotations

import hashlib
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


def _claim_three_child_tasks(
    proof: dict[str, dict[str, Any]], *, env: dict[str, str], repository: str,
    token: str, expected_sha: str,
) -> dict[str, dict[str, Any]]:
    """Atomically claim exactly three tasks, already bound to real child run IDs."""
    try:
        for key in (
            "ORCA_MULTI_LEASE_ENABLED", "ORCA_WORKER_ENABLED",
            "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
            "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
            "AUTONOMOUS_TEST_ADMISSION_POLICY", "ORCA_GLOBAL_HOLD_CLEAR",
            "FREE_ONLY_BILLING_GUARD_CONFIRMED", "ORCA_RUNNER_BILLING_GUARD_VERIFIED",
        ):
            if env.get(key, "").strip().lower() != "true":
                raise ChildDispatchError("parent_claim_gate_missing:" + key.lower())
        if env.get("CONFIRM_THREE_WORKER_EXECUTION") != "true":
            raise ChildDispatchError("parent_claim_explicit_approval_missing")
        for key in ("AUTO_APPLY_PATCH", "AUTO_DEPLOY", "CONTROL_TOWER_KILL_SWITCH"):
            if env.get(key, "false").strip().lower() != "false":
                raise ChildDispatchError("parent_claim_safety_flag_enabled:" + key.lower())
        from scripts.orca_approval_verifier import build_ed25519_verifier
        from scripts.orca_github_multi_lease_store import (
            GitHubMultiLeaseStateStore, MultiLeaseStateConflict,
        )
        from scripts.orca_multi_lease_queue import claim_batch
        from scripts.orca_state_branch_guard import require_protected_branch
        from scripts.orca_worker_bridge import resolve_claimed_instruction

        branch = env.get("ORCA_STATE_BRANCH", "orca-state")
        state_path = env.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json")
        require_protected_branch(repository=repository, branch=branch, token=token)
        store = GitHubMultiLeaseStateStore(
            token=token, repository=repository, branch=branch, path=state_path,
        )
        ref_sha, state = store.load()
        if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
            raise ChildDispatchError("parent_queue_safety_hold_active")
        catalog_path = Path(env.get(
            "AUTONOMOUS_LOOP_TASK_CATALOG", ".github/autonomous-loop-task-catalog.json"
        ))
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        public_keys = json.loads(env.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", ""))
        if (not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list)
                or not isinstance(public_keys, dict) or not public_keys):
            raise ChildDispatchError("parent_claim_inputs_invalid")
        workers = [
            {"owner": "github-actions:orca-independent-worker", "run_id": proof[slot]["run_id"]}
            for slot in ("1", "2", "3")
        ]

        def task_validator(task):
            resolve_claimed_instruction(
                task, catalog, expected_base_sha=expected_sha,
            )
            return True

        claimed_state, leases = claim_batch(
            state, expected_revision=state["revision"], workers=workers,
            approval_verifier=build_ed25519_verifier(public_keys),
            task_validator=task_validator, max_claims=3,
            lease_seconds=2400, require_three_worker_ids=True,
        )
        if len(leases) != 3:
            raise ChildDispatchError("parent_atomic_three_task_claim_unavailable")
        # Write the claim intent before the CAS. If the API response is lost
        # after GitHub commits, the exception path can still place a conservative
        # Recovery AI HOLD on these exact task identities.
        claim_journal = Path(env.get(
            "ORCA_CLAIMED_LEASE_MANIFEST", "/tmp/orca-parent-claimed-leases.json"
        ))
        claim_journal.parent.mkdir(parents=True, exist_ok=True)
        claim_journal.write_text(
            json.dumps({"leases_by_slot": {
                slot: lease for slot, lease in zip(("1", "2", "3"), leases)
            }}, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        store.commit(expected_ref_sha=ref_sha, new_state=claimed_state)
        _, readback = store.load()
        if readback.get("revision") != claimed_state.get("revision"):
            raise ChildDispatchError("parent_atomic_claim_readback_revision_mismatch")
        by_slot = {}
        for slot, worker, lease in zip(("1", "2", "3"), workers, leases):
            stored = readback.get("leases", {}).get(lease["lease_id"])
            if (stored != lease or stored.get("run_id") != worker["run_id"]
                    or stored.get("owner") != worker["owner"]):
                raise ChildDispatchError("parent_atomic_claim_readback_mismatch")
            by_slot[slot] = lease
        return by_slot
    except ChildDispatchError:
        raise
    except MultiLeaseStateConflict:
        raise ChildDispatchError("parent_atomic_claim_cas_conflict") from None
    except Exception as exc:
        raise ChildDispatchError("parent_atomic_claim_rejected:" + type(exc).__name__) from None


def dispatch_and_wait(
    *, env: dict[str, str] | None = None, opener: Callable = urllib.request.urlopen,
    sleep: Callable = time.sleep, monotonic: Callable = time.monotonic,
    timeout_seconds: int = 2700, poll_seconds: int = 5,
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
    claimed_leases_by_slot: dict[str, dict[str, Any]] | None = None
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
        deadline = monotonic() + timeout_seconds
        claimed_leases_by_slot = None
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
                if claimed_leases_by_slot is None:
                    if any(row.get("status") == "completed" for row in chosen):
                        raise ChildDispatchError("child_completed_before_atomic_claim")
                    if all(row.get("status") == "in_progress" for row in chosen):
                        try:
                            pending_proof = resolve_three_child_runs(
                                rows, correlation_id=nonce, repository=repository,
                                repository_id=int(values["GITHUB_REPOSITORY_ID"]),
                                expected_sha=sha, expected_ref=ref,
                                parent_run_id=parent_id, require_success=False,
                            )
                        except (KeyError, ValueError, ChildWorkerCorrelationError):
                            raise ChildDispatchError("child_run_preclaim_proof_rejected") from None
                        claimed_leases_by_slot = _claim_three_child_tasks(
                            pending_proof, env=values, repository=repository,
                            token=token, expected_sha=sha,
                        )
                if claimed_leases_by_slot is not None and all(
                    row.get("status") == "completed" for row in chosen
                ):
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
                            expected_lease = claimed_leases_by_slot[slot]
                            if (evidence["lease_id"] != expected_lease.get("lease_id")
                                    or evidence["task_id"] != expected_lease.get("task_id")
                                    or expected_lease.get("run_id") != child_id):
                                raise ChildDispatchError("child_artifact_parent_claim_mismatch")
                            child_archive_sha256 = hashlib.sha256(archives[0].read_bytes()).hexdigest()
                            verified_children[slot] = {
                                **child, "task_id": evidence["task_id"],
                                "child_archive_sha256": child_archive_sha256,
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
                        "head_sha": sha, "leases_by_slot": claimed_leases_by_slot,
                        "children": verified_children,
                    }
            sleep(poll_seconds)
        raise ChildDispatchError("child_runs_completion_timeout")
    except Exception as exc:
        # If the parent already committed the atomic three-task claim, preserve
        # an orchestration-level HOLD manifest. This is not a child failure
        # receipt and cannot authorize retry; it records only that the parent
        # could not verify the complete signed batch.
        if not isinstance(claimed_leases_by_slot, dict):
            journal = Path(values.get(
                "ORCA_CLAIMED_LEASE_MANIFEST", "/tmp/orca-parent-claimed-leases.json"
            ))
            try:
                journal_value = json.loads(journal.read_text(encoding="utf-8"))
                journal_leases = journal_value.get("leases_by_slot") if isinstance(journal_value, dict) else None
                if isinstance(journal_leases, dict):
                    claimed_leases_by_slot = journal_leases
            except (OSError, UnicodeError, json.JSONDecodeError):
                claimed_leases_by_slot = None
        if isinstance(claimed_leases_by_slot, dict) and set(claimed_leases_by_slot) == {"1", "2", "3"}:
            reason_code = str(exc).lower() if isinstance(exc, ChildDispatchError) else "child_dispatch_failed"
            failure_manifest = {
                "schema_version": 1,
                "correlation_id": nonce,
                "parent_run_id": parent_id,
                "parent_run_attempt": int(attempt),
                "parent_sha": sha,
                "reason_code": reason_code[:120],
                "leases_by_slot": claimed_leases_by_slot,
            }
            target = Path(values.get(
                "ORCA_DISPATCH_FAILURE_MANIFEST", "/tmp/orca-dispatch-failure.json"
            ))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(failure_manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                encoding="utf-8",
            )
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
            json.dumps(batch, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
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

"""Execute one bounded Orca task inside one real GitHub Actions child run.

This adapter deliberately claims at most one task. Three independent workflow
runs share the CAS queue; no in-process worker pool or synthetic run identity is
used. Patch application, merge, deploy, and retry remain disabled.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path


class ChildWorkerAdapterError(RuntimeError):
    """A child worker cannot safely claim or execute one task."""


def _true(env: dict[str, str], key: str) -> None:
    if env.get(key, "").strip().lower() != "true":
        raise ChildWorkerAdapterError("execution_gate_missing:" + key.lower())


def _validate_env(env: dict[str, str]) -> None:
    for key in (
        "ORCA_MULTI_LEASE_ENABLED", "ORCA_WORKER_ENABLED",
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY", "AUTONOMOUS_TEST_ADMISSION_POLICY",
        "ORCA_GLOBAL_HOLD_CLEAR", "ORCA_BUDGET_EVIDENCE_VERIFIED",
        "FREE_ONLY_BILLING_GUARD_CONFIRMED", "LOCAL_MODEL_INFERENCE_VERIFIED",
    ):
        _true(env, key)
    for key in ("AUTO_APPLY_PATCH", "AUTO_DEPLOY", "CONTROL_TOWER_KILL_SWITCH"):
        if env.get(key, "false").strip().lower() != "false":
            raise ChildWorkerAdapterError("execution_safety_flag_enabled:" + key.lower())
    if env.get("LOCAL_MODEL_PROVIDER") != "litert-lm":
        raise ChildWorkerAdapterError("local_model_provider_not_litert_lm")
    if env.get("RSI_LOCAL_TASK_MODEL_NAME") != "gemma4-e2b":
        raise ChildWorkerAdapterError("required_gemma4_e2b_model_not_verified")
    if env.get("RSI_LOCAL_MODEL_NAME") != "gemma4-e2b":
        raise ChildWorkerAdapterError("local_model_name_mismatch")
    if env.get("RSI_LOCAL_MODEL_PROTOCOL") != "openai-compatible":
        raise ChildWorkerAdapterError("local_model_protocol_not_openai_compatible")
    if env.get("RSI_LOCAL_MODEL_BASE_URL") != "http://127.0.0.1:9379/v1":
        raise ChildWorkerAdapterError("local_model_endpoint_not_litert_loopback")
    if env.get("MAX_TASKS") != "1":
        raise ChildWorkerAdapterError("child_worker_requires_max_tasks_1")


def _validate_parent_run(env: dict[str, str], *, repository: str, token: str,
                         child_sha: str, opener=None) -> None:
    import urllib.error
    import urllib.request

    parent_id = env.get("ORCA_PARENT_RUN_ID", "").strip()
    nonce = env.get("ORCA_CORRELATION_ID", "").strip()
    slot = env.get("ORCA_WORKER_SLOT", "").strip()
    if (not parent_id.isdigit() or int(parent_id) <= 0
            or not re.fullmatch(r"[0-9a-f]{32}", nonce)
            or slot not in {"1", "2", "3"}):
        raise ChildWorkerAdapterError("child_parent_dispatch_binding_invalid")
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repository}/actions/runs/{parent_id}",
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"},
    )
    try:
        with (opener or urllib.request.urlopen)(request, timeout=15) as response:
            parent = json.loads(response.read(1_000_000).decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        raise ChildWorkerAdapterError("child_parent_run_unverifiable") from None
    if (not isinstance(parent, dict)
            or str(parent.get("id")) != parent_id
            or parent.get("path") != ".github/workflows/orca-three-worker-goal-runtime.yml"
            or parent.get("event") != "workflow_dispatch"
            or parent.get("head_branch") != "main"
            or parent.get("head_sha") != child_sha
            or parent.get("status") != "in_progress"):
        raise ChildWorkerAdapterError("child_parent_run_binding_mismatch")



def _validate_three_child_barrier(
    runs: list[dict], *, env: dict[str, str], repository: str, child_sha: str,
) -> dict[str, dict]:
    """Require all three nonce-correlated real child runs before any queue claim."""
    from scripts.orca_child_worker_correlation import (
        ChildWorkerCorrelationError, resolve_three_child_runs,
    )

    try:
        repository_id = int(env.get("GITHUB_REPOSITORY_ID", ""))
        return resolve_three_child_runs(
            runs,
            correlation_id=env.get("ORCA_CORRELATION_ID", ""),
            repository=repository,
            repository_id=repository_id,
            expected_sha=child_sha,
            expected_ref="refs/heads/main",
            parent_run_id=env.get("ORCA_PARENT_RUN_ID", ""),
            require_success=False,
        )
    except (ValueError, ChildWorkerCorrelationError):
        raise ChildWorkerAdapterError("three_child_barrier_not_satisfied") from None


def _wait_for_three_child_barrier(
    *, env: dict[str, str], repository: str, token: str, child_sha: str,
    opener=None, sleep=None, timeout_seconds: int = 1200, poll_seconds: int = 5,
) -> dict[str, dict]:
    """Wait until all three independently dispatched child runs exist and are viable."""
    import time
    import urllib.error
    import urllib.request

    opener = opener or urllib.request.urlopen
    sleep = sleep or time.sleep
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{repository}/actions/runs"
            "?branch=main&event=workflow_dispatch&per_page=100",
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with opener(request, timeout=15) as response:
                payload = json.loads(response.read(2_000_000).decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            raise ChildWorkerAdapterError("three_child_barrier_api_unavailable") from None
        rows = payload.get("workflow_runs") if isinstance(payload, dict) else None
        try:
            return _validate_three_child_barrier(
                rows, env=env, repository=repository, child_sha=child_sha,
            )
        except ChildWorkerAdapterError:
            sleep(poll_seconds)
    raise ChildWorkerAdapterError("three_child_dispatch_barrier_timeout")


def _wait_for_preclaimed_lease(
    store, *, run_id: str, expected_base_sha: str,
    sleep=time.sleep, timeout_seconds: int = 600,
) -> dict:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        _, state = store.load()
        if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
            raise ChildWorkerAdapterError("multi_lease_safety_hold_active")
        leases = state.get("leases")
        if not isinstance(leases, dict):
            raise ChildWorkerAdapterError("preclaimed_lease_state_invalid")
        matches = [
            lease for lease in leases.values()
            if isinstance(lease, dict) and lease.get("run_id") == run_id
        ]
        if len(matches) > 1:
            raise ChildWorkerAdapterError("preclaimed_lease_ambiguous")
        if len(matches) == 1:
            lease = matches[0]
            task = next((row for row in state.get("tasks", [])
                         if isinstance(row, dict) and row.get("task_id") == lease.get("task_id")), None)
            if (not isinstance(task, dict) or task.get("status") != "leased"
                    or task.get("active_lease_id") != lease.get("lease_id")
                    or task.get("base_sha") != expected_base_sha
                    or lease.get("base_sha") != expected_base_sha):
                raise ChildWorkerAdapterError("preclaimed_lease_task_binding_invalid")
            return dict(lease)
        sleep(5)
    raise ChildWorkerAdapterError("parent_atomic_child_lease_timeout")


def run_one_child_task(*, env: dict[str, str] | None = None) -> dict:
    values = dict(os.environ if env is None else env)
    _validate_env(values)

    from scripts.orca_budget_attestation import validate_attestation
    from scripts.orca_state_branch_guard import require_protected_branch
    from scripts.orca_approval_verifier import build_ed25519_verifier
    from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
    from scripts.orca_multi_lease_runtime import run_parallel
    from scripts.orca_parallel_goal_runtime import isolated_goal_runtime_worker_factory

    token = values.get("GITHUB_TOKEN", "").strip()
    repository = values.get("GITHUB_REPOSITORY", "").strip()
    run_id = values.get("GITHUB_RUN_ID", "").strip()
    attempt = values.get("GITHUB_RUN_ATTEMPT", "").strip()
    base_sha = values.get("GITHUB_SHA", "").strip()
    if (not token or not repository
            or not run_id.isdigit() or int(run_id) <= 0
            or not attempt.isdigit() or int(attempt) <= 0
            or len(base_sha) != 40 or any(c not in "0123456789abcdef" for c in base_sha)):
        raise ChildWorkerAdapterError("github_child_identity_invalid")
    if values.get("GITHUB_WORKFLOW_REF", "").split("@", 1)[0] != (
        f"{repository}/.github/workflows/orca-independent-worker.yml"
    ):
        raise ChildWorkerAdapterError("child_workflow_ref_mismatch")
    _validate_parent_run(values, repository=repository, token=token, child_sha=base_sha)
    _wait_for_three_child_barrier(
        env=values, repository=repository, token=token, child_sha=base_sha,
    )

    try:
        public_keys = json.loads(values.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", ""))
        if not isinstance(public_keys, dict) or not public_keys:
            raise ValueError
        attestation = json.loads(Path(values.get(
            "ORCA_BUDGET_ATTESTATION_PATH", "/tmp/orca-budget-attestation.json"
        )).read_text(encoding="utf-8"))
        validate_attestation(
            attestation, repository=repository, run_id=run_id,
            run_attempt=attempt, base_sha=base_sha,
        )
    except Exception:
        raise ChildWorkerAdapterError("child_budget_or_approval_evidence_invalid") from None

    recovery_path = Path(values.get("ORCA_RECOVERY_AI_STATE_PATH", "/tmp/recovery-ai-state.json"))
    if not recovery_path.is_file():
        raise ChildWorkerAdapterError("canonical_recovery_ai_state_missing")
    branch = values.get("ORCA_STATE_BRANCH", "orca-state")
    require_protected_branch(repository=repository, branch=branch, token=token)
    store = GitHubMultiLeaseStateStore(
        token=token, repository=repository, branch=branch,
        path=values.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
    )
    preclaimed_lease = _wait_for_preclaimed_lease(
        store, run_id=run_id, expected_base_sha=base_sha,
    )

    catalog_path = Path(values.get(
        "AUTONOMOUS_LOOP_TASK_CATALOG", ".github/autonomous-loop-task-catalog.json"
    ))
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise ChildWorkerAdapterError("runtime_catalog_unavailable") from None
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise ChildWorkerAdapterError("runtime_catalog_invalid")

    factory = isolated_goal_runtime_worker_factory(
        repo_root=Path(values.get("GITHUB_WORKSPACE", ".")).resolve(),
        scratch_root=Path(values.get("RUNNER_TEMP", "/tmp")) / "orca-independent-worker",
        recovery_ai_state_path=recovery_path,
    )
    result = run_parallel(
        store=store,
        workers=[{"owner": "github-actions:orca-independent-worker", "run_id": run_id}],
        catalog=catalog, expected_base_sha=base_sha,
        approval_verifier=build_ed25519_verifier(public_keys),
        worker_factory=factory, max_workers=1, lease_seconds=2400,
        preclaimed_lease=preclaimed_lease,
    )
    if result.get("claimed") != 1 or len(result.get("workers", {})) != 1:
        raise ChildWorkerAdapterError("child_worker_did_not_claim_exactly_one_task")

    # Export the single task's exact receipt and the post-transition queue
    # snapshot. Recovery AI is reconciled only for a validated failed receipt.
    worker_rows = result["workers"]
    task_id, row = next(iter(worker_rows.items()))
    failure_rows = []
    if isinstance(row, dict) and row.get("status") == "FAILED":
        receipt = row.get("worker_receipt")
        worker_result = row.get("worker_result")
        local_recovery = row.get("local_recovery_ai_state")
        if (not isinstance(receipt, dict) or not isinstance(worker_result, dict)
                or worker_result.get("task_id") != task_id
                or worker_result.get("status") not in {"FAIL", "TIMEOUT"}
                or not isinstance(local_recovery, dict)
                or not isinstance(local_recovery.get("tasks"), dict)
                or task_id not in local_recovery["tasks"]):
            raise ChildWorkerAdapterError("child_failure_receipt_invalid")
        snapshot = json.loads(recovery_path.read_text(encoding="utf-8"))
        if not isinstance(snapshot.get("tasks"), dict):
            raise ChildWorkerAdapterError("child_recovery_snapshot_invalid")
        snapshot["tasks"][task_id] = local_recovery["tasks"][task_id]
        recovery_path.write_text(
            json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        failed = dict(worker_result)
        failed["worker_receipt"] = receipt
        failure_rows.append(failed)

    result_path = Path(values.get("ORCA_MULTI_LEASE_RESULTS_PATH", "/tmp/orca-child-worker-results.json"))
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    failures_path = Path(values.get("ORCA_MULTI_LEASE_FAILURE_RESULTS_PATH", "/tmp/minimal-autonomous-loop.jsonl"))
    failures_path.write_text(
        "".join(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n" for item in failure_rows),
        encoding="utf-8",
    )
    _, final_state = store.load()
    evidence_path = Path(values.get("ORCA_MULTI_LEASE_EVIDENCE_PATH", "/tmp/orca-multi-lease-queue.json"))
    evidence_path.write_text(
        json.dumps({"results": final_state.get("results", [])}, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> int:
    try:
        result = run_one_child_task()
        print(json.dumps({
            "status": result.get("status"), "claimed": result.get("claimed"),
            "workers": result.get("workers"), "run_id": os.environ.get("GITHUB_RUN_ID"),
            "execution_authorized": False, "patch_authorized": False,
            "merge_deploy_authorized": False,
        }, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ChildWorkerAdapterError) else "child_worker_adapter_failed"
        print(json.dumps({
            "status": "BLOCKED", "reason_code": reason[:120],
            "workers_started": False, "execution_authorized": False,
            "patch_authorized": False, "merge_deploy_authorized": False,
        }, sort_keys=True))
        return 80


if __name__ == "__main__":
    raise SystemExit(main())

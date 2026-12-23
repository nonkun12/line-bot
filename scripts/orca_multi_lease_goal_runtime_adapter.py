"""Opt-in three-worker Goal Runtime entrypoint for the protected Orca multi-lease queue.

This entrypoint is deliberately separate from the legacy single-lease adapter.
It requires the existing workflow attestations, a protected state branch, real
Ed25519 approvals, a populated pre-created queue, and a verified runner-local
LiteRT-LM/Gemma 4 E2B inference path. It never seeds approvals or applies/merges changes.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


class MultiLeaseAdapterError(RuntimeError):
    """The three-worker runtime cannot safely start."""


def _require_true(env: dict[str, str], key: str) -> None:
    if env.get(key, "").strip().lower() != "true":
        raise MultiLeaseAdapterError("execution_gate_missing:" + key.lower())


def validate_environment(env: dict[str, str] | None = None) -> None:
    values = os.environ if env is None else env
    for key in (
        "ORCA_MULTI_LEASE_ENABLED",
        "ORCA_WORKER_ENABLED",
        "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
        "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
        "ORCA_GLOBAL_HOLD_CLEAR",
        "ORCA_BUDGET_EVIDENCE_VERIFIED",
        "FREE_ONLY_BILLING_GUARD_CONFIRMED",
        "LOCAL_MODEL_INFERENCE_VERIFIED",
    ):
        _require_true(values, key)
    for key in ("AUTO_APPLY_PATCH", "AUTO_DEPLOY", "CONTROL_TOWER_KILL_SWITCH"):
        if values.get(key, "false").strip().lower() != "false":
            raise MultiLeaseAdapterError("execution_safety_flag_enabled:" + key.lower())
    if values.get("LOCAL_MODEL_PROVIDER") != "litert-lm":
        raise MultiLeaseAdapterError("local_model_provider_not_litert_lm")
    if values.get("RSI_LOCAL_TASK_MODEL_NAME") != "gemma4-e2b":
        raise MultiLeaseAdapterError("required_gemma4_e2b_model_not_verified")
    if values.get("RSI_LOCAL_MODEL_NAME") != "gemma4-e2b":
        raise MultiLeaseAdapterError("local_model_name_mismatch")
    if values.get("RSI_LOCAL_MODEL_PROTOCOL") != "openai-compatible":
        raise MultiLeaseAdapterError("local_model_protocol_not_openai_compatible")
    if values.get("RSI_LOCAL_MODEL_BASE_URL") != "http://127.0.0.1:9379/v1":
        raise MultiLeaseAdapterError("local_model_endpoint_not_litert_loopback")
    if values.get("MAX_TASKS") != "3":
        raise MultiLeaseAdapterError("three_worker_dispatch_requires_max_tasks_3")


def run_three_workers(*, env: dict[str, str] | None = None) -> dict:
    values = os.environ if env is None else env
    validate_environment(values)

    # The current implementation fabricates three worker identities inside one
    # runner and executes them through a ThreadPoolExecutor. That is useful for
    # local concurrency tests, but it is not three independent GitHub Actions
    # jobs or three independently attestable execution identities. Refuse to
    # claim any lease until the matrix-job/OIDC receipt protocol replaces it.
    raise MultiLeaseAdapterError("independent_worker_jobs_not_implemented")

    from scripts.orca_budget_attestation import validate_attestation
    from scripts.orca_state_branch_guard import require_protected_branch
    from scripts.orca_approval_verifier import build_ed25519_verifier
    from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
    from scripts.orca_multi_lease_runtime import run_parallel
    from scripts.orca_parallel_goal_runtime import isolated_goal_runtime_worker_factory

    token = values.get("GITHUB_TOKEN", "").strip()
    repository = values.get("GITHUB_REPOSITORY", "").strip()
    run_id = values.get("GITHUB_RUN_ID", "").strip()
    actor = values.get("GITHUB_ACTOR", "").strip()
    base_sha = values.get("GITHUB_SHA", "").strip()
    raw_keys = values.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "")
    if not token or not repository or not run_id or not actor:
        raise MultiLeaseAdapterError("github_runtime_identity_missing")
    if len(base_sha) != 40 or any(c not in "0123456789abcdef" for c in base_sha):
        raise MultiLeaseAdapterError("github_base_sha_invalid")
    try:
        public_keys = json.loads(raw_keys)
    except (TypeError, ValueError):
        raise MultiLeaseAdapterError("approval_public_keys_invalid") from None
    if not isinstance(public_keys, dict) or not public_keys:
        raise MultiLeaseAdapterError("approval_public_keys_missing")

    attestation_path = Path(values.get(
        "ORCA_BUDGET_ATTESTATION_PATH", "/tmp/orca-budget-attestation.json"
    ))
    try:
        attestation = json.loads(attestation_path.read_text(encoding="utf-8"))
        validate_attestation(
            attestation,
            repository=repository,
            run_id=run_id,
            run_attempt=values.get("GITHUB_RUN_ATTEMPT", ""),
            base_sha=base_sha,
        )
    except Exception:
        raise MultiLeaseAdapterError("budget_attestation_invalid") from None

    recovery_state_path = values.get("ORCA_RECOVERY_AI_STATE_PATH", "").strip()
    if not recovery_state_path or not Path(recovery_state_path).is_file():
        raise MultiLeaseAdapterError("canonical_recovery_ai_state_missing")

    branch = values.get("ORCA_STATE_BRANCH", "orca-state")
    require_protected_branch(repository=repository, branch=branch, token=token)
    store = GitHubMultiLeaseStateStore(
        token=token,
        repository=repository,
        branch=branch,
        path=values.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
    )
    # load() is intentionally not replaced with a seed/init fallback. A missing
    # state file, empty queue, or invalid schema blocks before any worker starts.
    _, state = store.load()
    if state.get("global_hold") is not False or state.get("emergency_stop") is not False:
        raise MultiLeaseAdapterError("multi_lease_safety_hold_active")
    queued = [task for task in state.get("tasks", []) if task.get("status") == "queued"]
    if len(queued) < 3:
        raise MultiLeaseAdapterError("three_approved_queued_tasks_required")

    catalog_path = Path(values.get(
        "AUTONOMOUS_LOOP_TASK_CATALOG", ".github/autonomous-loop-task-catalog.json"
    ))
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise MultiLeaseAdapterError("runtime_catalog_unavailable") from None
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise MultiLeaseAdapterError("runtime_catalog_invalid")

    workers = [
        {
            "owner": f"github-actions:{actor}:worker-{index}",
            "run_id": f"{run_id}:{index}",
        }
        for index in range(1, 4)
    ]
    factory = isolated_goal_runtime_worker_factory(
        repo_root=Path(values.get("GITHUB_WORKSPACE", ".")).resolve(),
        scratch_root=Path(values.get("RUNNER_TEMP", "/tmp")) / "orca-three-worker",
        recovery_ai_state_path=recovery_state_path,
    )
    result = run_parallel(
        store=store,
        workers=workers,
        catalog=catalog,
        expected_base_sha=base_sha,
        approval_verifier=build_ed25519_verifier(public_keys),
        worker_factory=factory,
        max_workers=3,
        lease_seconds=900,
    )

    # Reconcile only the exact failed task records from each isolated worker.
    # Every worker started from the same canonical snapshot, so merge only
    # task-keyed records and reject duplicate or missing identities.
    failure_rows = []
    local_snapshot = json.loads(Path(recovery_state_path).read_text(encoding="utf-8"))
    if (
        not isinstance(local_snapshot, dict)
        or local_snapshot.get("schema_version") != 1
        or not isinstance(local_snapshot.get("tasks"), dict)
        or "checkpoint" not in local_snapshot
    ):
        raise MultiLeaseAdapterError("canonical_recovery_ai_state_invalid")
    merged_recovery = json.loads(json.dumps(local_snapshot))
    seen_failure_tasks = set()
    for task_id, worker_row in result.get("workers", {}).items():
        if not isinstance(worker_row, dict) or worker_row.get("status") != "FAILED":
            continue
        worker_receipt = worker_row.get("worker_receipt")
        worker_result = worker_row.get("worker_result")
        worker_recovery = worker_row.get("local_recovery_ai_state")
        if (
            not isinstance(worker_receipt, dict)
            or not isinstance(worker_result, dict)
            or worker_result.get("task_id") != task_id
            or worker_result.get("status") not in {"FAIL", "TIMEOUT"}
            or not isinstance(worker_recovery, dict)
            or worker_recovery.get("schema_version") != 1
            or not isinstance(worker_recovery.get("tasks"), dict)
            or "checkpoint" not in worker_recovery
            or task_id not in worker_recovery["tasks"]
            or task_id in seen_failure_tasks
        ):
            raise MultiLeaseAdapterError("worker_failure_recovery_binding_invalid")
        lease = worker_result.get("orca_lease")
        if (
            not isinstance(lease, dict)
            or lease.get("lease_id") != worker_receipt.get("result", {}).get("orca_lease", {}).get("lease_id")
            or lease.get("run_id") != worker_receipt.get("result", {}).get("orca_lease", {}).get("run_id")
        ):
            raise MultiLeaseAdapterError("worker_failure_lease_binding_invalid")
        merged_recovery["tasks"][task_id] = worker_recovery["tasks"][task_id]
        row = dict(worker_result)
        row["worker_receipt"] = worker_receipt
        failure_rows.append(row)
        seen_failure_tasks.add(task_id)

    if failure_rows:
        recovery_path = Path(recovery_state_path)
        recovery_path.write_text(
            json.dumps(merged_recovery, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
    failure_results_path = Path(values.get(
        "ORCA_MULTI_LEASE_FAILURE_RESULTS_PATH", "/tmp/minimal-autonomous-loop.jsonl"
    ))
    failure_results_path.parent.mkdir(parents=True, exist_ok=True)
    failure_results_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in failure_rows),
        encoding="utf-8",
    )

    # Export only the canonical queue receipts needed by the independent
    # failure-evidence attestor. Never export approvals, task instructions, or
    # other queue state into the run artifact.
    _, final_state = store.load()
    evidence_path = Path(values.get(
        "ORCA_MULTI_LEASE_EVIDENCE_PATH", "/tmp/orca-multi-lease-queue.json"
    ))
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    receipts = final_state.get("results", [])
    if not isinstance(receipts, list):
        raise MultiLeaseAdapterError("multi_lease_receipts_invalid")
    evidence_path.write_text(
        json.dumps({"results": receipts}, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return result


def main() -> int:
    try:
        result = run_three_workers()
        output_path = Path(os.environ.get(
            "ORCA_MULTI_LEASE_RESULTS_PATH", "/tmp/orca-multi-lease-results.json"
        ))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        safe_workers = {}
        for task_id, row in result.get("workers", {}).items():
            safe_workers[task_id] = {
                key: value for key, value in row.items() if key != "patch_base64"
            }
        print(json.dumps({
            "status": result.get("status"),
            "claimed": result.get("claimed"),
            "workers": safe_workers,
            "results_path": str(output_path),
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, MultiLeaseAdapterError) else "multi_lease_adapter_failed"
        print(json.dumps({
            "status": "BLOCKED",
            "reason_code": reason[:120],
            "workers_started": False,
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }, sort_keys=True))
        return 80


if __name__ == "__main__":
    raise SystemExit(main())

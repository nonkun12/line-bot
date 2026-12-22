"""Opt-in three-worker Goal Runtime entrypoint for the protected Orca multi-lease queue.

This entrypoint is deliberately separate from the legacy single-lease adapter.
It requires the existing workflow attestations, a protected state branch, real
Ed25519 approvals, a populated pre-created queue, and a verified runner-local
Ollama/LFM3 inference path. It never seeds approvals or applies/merges changes.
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
        "AUTONOMOUS_TEST_ADMISSION_POLICY",
        "ORCA_GLOBAL_HOLD_CLEAR",
        "ORCA_BUDGET_EVIDENCE_VERIFIED",
        "FREE_ONLY_BILLING_GUARD_CONFIRMED",
        "LOCAL_MODEL_INFERENCE_VERIFIED",
    ):
        _require_true(values, key)
    for key in ("AUTO_APPLY_PATCH", "AUTO_DEPLOY", "CONTROL_TOWER_KILL_SWITCH"):
        if values.get(key, "false").strip().lower() != "false":
            raise MultiLeaseAdapterError("execution_safety_flag_enabled:" + key.lower())
    if values.get("LOCAL_MODEL_PROVIDER") != "ollama":
        raise MultiLeaseAdapterError("local_model_provider_not_ollama")
    if values.get("RSI_LOCAL_TASK_MODEL_NAME") != "lfm3:1.7b-qad-q4_0":
        raise MultiLeaseAdapterError("required_local_lfm3_model_not_verified")
    if values.get("MAX_TASKS") != "3":
        raise MultiLeaseAdapterError("three_worker_dispatch_requires_max_tasks_3")


def validate_queued_tasks_not_held(queue_state: dict, durable_loop_state: dict) -> None:
    """Prevent any Recovery AI HOLD task from being re-claimed after lease expiry."""
    recovery = durable_loop_state.get("recovery_ai") if isinstance(durable_loop_state, dict) else None
    tasks = recovery.get("tasks") if isinstance(recovery, dict) else None
    if (not isinstance(recovery, dict) or recovery.get("schema_version") != 1
            or not isinstance(tasks, dict) or "checkpoint" not in recovery):
        raise MultiLeaseAdapterError("durable_recovery_ai_state_missing_or_invalid")
    queued = [row for row in queue_state.get("tasks", []) if isinstance(row, dict) and row.get("status") == "queued"]
    for task in queued:
        record = tasks.get(task.get("task_id"))
        if isinstance(record, dict) and record.get("held") is True:
            raise MultiLeaseAdapterError("recovery_ai_hold_blocks_queued_task")


def run_three_workers(*, env: dict[str, str] | None = None) -> dict:
    values = os.environ if env is None else env
    validate_environment(values)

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
    durable_loop_path = Path(values.get("AUTONOMOUS_LOOP_STATE_PATH", "/tmp/autonomous-loop-state.json"))
    try:
        durable_loop_state = json.loads(durable_loop_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise MultiLeaseAdapterError("durable_recovery_ai_state_unavailable") from None
    validate_queued_tasks_not_held(state, durable_loop_state)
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
    evidence_payload = {"schema_version": 1, "results": receipts}
    evidence_bytes = (json.dumps(evidence_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    evidence_path.write_bytes(evidence_bytes)

    # Emit only exact FAILED/QUARANTINED task-to-lease bindings. A worker failure
    # without a matching immutable failed queue receipt remains non-retryable.
    receipt_by_lease = {
        row.get("lease_id"): row for row in receipts
        if isinstance(row, dict) and isinstance(row.get("lease_id"), str)
    }
    source_failures = []
    unbound_failures = []
    review_holds = []
    for task_id, worker_result in result.get("workers", {}).items():
        if not isinstance(worker_result, dict):
            continue
        if worker_result.get("status") == "PROVISIONAL_PENDING_REA":
            review_holds.append({
                "schema_version": 1,
                "repository": repository,
                "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
                "source_run_id": run_id,
                "source_run_attempt": int(values.get("GITHUB_RUN_ATTEMPT", "0")),
                "source_run_sha": base_sha,
                "task_id": task_id,
                "worker_run_id": worker_result.get("worker_run_id"),
                "lease_id": worker_result.get("lease_id"),
                "candidate_sha": worker_result.get("produced_sha"),
                "run_nonce": worker_result.get("run_nonce"),
                "patch_sha256": worker_result.get("patch_sha256"),
                "reason_code": "provisional_rea_pending_review",
            })
            continue
        if worker_result.get("status") not in {"FAILED", "QUARANTINED"}:
            continue
        lease_id = worker_result.get("lease_id")
        worker_run_id = worker_result.get("worker_run_id")
        receipt = receipt_by_lease.get(lease_id)
        common = {
            "schema_version": 1,
            "repository": repository,
            "source_workflow_path": ".github/workflows/distributed-autonomous-loop.yml",
            "source_run_id": run_id,
            "source_run_attempt": int(values.get("GITHUB_RUN_ATTEMPT", "0")),
            "source_run_sha": base_sha,
            "task_id": task_id,
            "worker_run_id": worker_run_id,
            "lease_id": lease_id,
        }
        if (
            isinstance(task_id, str) and isinstance(lease_id, str)
            and isinstance(worker_run_id, str)
            and isinstance(receipt, dict) and receipt.get("status") == "failed"
            and receipt.get("task_id") == task_id
            and receipt.get("run_id") == worker_run_id
            and receipt.get("base_sha") == base_sha
            and isinstance(receipt.get("evidence_sha256"), str)
            and len(receipt["evidence_sha256"]) == 64
        ):
            source_failures.append({
                **common,
                "queue_evidence_sha256": receipt["evidence_sha256"],
            })
        else:
            # Preserve the Recovery HOLD, but never mint a retry identity when
            # the immutable failed queue receipt is missing or ambiguous.
            unbound_failures.append({
                **common,
                "reason_code": "missing_or_mismatched_queue_receipt",
            })
    failure_path = Path(values.get(
        "ORCA_THREE_WORKER_FAILURE_EVIDENCE_PATH", "/tmp/orca-three-worker-failure-evidence.json"
    ))
    failure_path.parent.mkdir(parents=True, exist_ok=True)
    failure_path.write_text(
        json.dumps({
            "schema_version": 1,
            "source_failures": source_failures,
            "unbound_failures": unbound_failures,
            "review_holds": review_holds,
        }, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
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

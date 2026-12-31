"""Opt-in three-worker Goal Runtime entrypoint for the protected Orca multi-lease queue.

This entrypoint is deliberately separate from the legacy single-lease adapter.
It requires the existing workflow attestations, a protected state branch, real
Ed25519 approvals, a populated pre-created queue, and a verified runner-local
LiteRT-LM/Gemma 4 E2B inference path. It never seeds approvals or applies/merges changes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path


class MultiLeaseAdapterError(RuntimeError):
    """The three-worker runtime cannot safely start or attest its outcome."""

    def __init__(self, message: str, *, workers_started: bool = False):
        super().__init__(message)
        self.workers_started = workers_started


def build_receipt_evidence(
    *, repository: str, run_id: str, run_attempt: int, base_sha: str,
    queue_branch: str, queue_path: str, queue_ref_sha: str,
    queue_revision: int, receipts: list[dict],
    source_workflow: str = ".github/workflows/distributed-autonomous-loop.yml",
    expected_task_ids: list[str] | None = None,
    worker_outcomes: dict[str, dict] | None = None,
) -> dict:
    """Build a minimal provenance envelope around immutable queue receipts.

    The artifact is a pointer/evidence bundle, not a replacement for the
    authoritative queue document. It intentionally excludes tasks, approvals,
    active leases, and retry ledgers.
    """
    if (not isinstance(repository, str) or repository.count("/") != 1
            or not isinstance(run_id, str) or not run_id.isdigit() or int(run_id) <= 0
            or type(run_attempt) is not int or run_attempt <= 0
            or not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha)
            or not isinstance(queue_branch, str) or not queue_branch
            or not isinstance(queue_path, str) or not queue_path
            or not isinstance(queue_ref_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", queue_ref_sha)
            or type(queue_revision) is not int or queue_revision < 0
            or source_workflow not in {".github/workflows/distributed-autonomous-loop.yml", ".github/workflows/orca-three-worker-goal-runtime.yml", ".github/workflows/orca-one-worker-canary.yml"}
            or not isinstance(receipts, list)
            or any(not isinstance(row, dict) for row in receipts)):
        raise MultiLeaseAdapterError("multi_lease_receipt_evidence_invalid")
    # The queue is durable across runs. Export only receipts bound to this
    # exact source run/attempt/SHA; historical receipts belong to other recovery
    # investigations and must not be attributed to the current workflow artifact.
    matching_receipts = [
        row for row in receipts
        if row.get("source_run_id") == run_id
        and row.get("source_run_attempt") == run_attempt
    ]
    if expected_task_ids is not None:
        if (not isinstance(expected_task_ids, list) or not 1 <= len(expected_task_ids) <= 3
                or any(not isinstance(item, str) or not item.strip() for item in expected_task_ids)
                or len(set(expected_task_ids)) != len(expected_task_ids)):
            raise MultiLeaseAdapterError("multi_lease_expected_task_ids_invalid")
        matched_ids = [row.get("task_id") for row in matching_receipts]
        if len(matched_ids) != len(set(matched_ids)) or not set(matched_ids).issubset(set(expected_task_ids)):
            raise MultiLeaseAdapterError("multi_lease_current_run_receipts_invalid")
        if worker_outcomes is None:
            if len(matched_ids) != len(expected_task_ids) or set(matched_ids) != set(expected_task_ids):
                raise MultiLeaseAdapterError("multi_lease_current_run_receipts_incomplete")
            safe_worker_outcomes = {}
        else:
            if (not isinstance(worker_outcomes, dict)
                    or set(worker_outcomes) != set(expected_task_ids)
                    or any(not isinstance(row, dict) for row in worker_outcomes.values())):
                raise MultiLeaseAdapterError("multi_lease_worker_outcomes_incomplete")
            safe_worker_outcomes = {}
            receipt_ids = set(matched_ids)
            # NOT_STARTED and REA-pending outcomes have no terminal queue
            # receipt by design. Preserve them in the source-run evidence
            # without fabricating a failure receipt or retry authorization.
            pending_without_terminal_receipt = {
                "NOT_STARTED", "PATCH_PENDING_REA",
                "PROVISIONAL_PENDING_REA", "QUARANTINED",
            }
            for task_id, outcome in worker_outcomes.items():
                status = outcome.get("status")
                lease_id = outcome.get("lease_id")
                if status not in {"REVIEW_PENDING", "PATCH_PENDING_REA", "PROVISIONAL_PENDING_REA", "FAILED", "NOT_STARTED", "QUARANTINED"}:
                    raise MultiLeaseAdapterError("multi_lease_worker_outcome_status_invalid")
                if not isinstance(lease_id, str) or not lease_id:
                    raise MultiLeaseAdapterError("multi_lease_worker_outcome_lease_invalid")
                if task_id not in receipt_ids and status not in pending_without_terminal_receipt:
                    raise MultiLeaseAdapterError("multi_lease_current_run_receipts_incomplete")
                safe = {"status": status, "lease_id": lease_id}
                for key in ("result_status", "produced_sha", "run_nonce", "patch_sha256", "changed_paths", "rea_verification_required"):
                    value = outcome.get(key)
                    if key == "changed_paths" and isinstance(value, list) and all(isinstance(item, str) for item in value):
                        safe[key] = sorted(value)
                    elif key == "rea_verification_required" and type(value) is bool:
                        safe[key] = value
                    elif key != "changed_paths" and isinstance(value, str) and len(value) <= 256:
                        safe[key] = value
                if status == "FAILED":
                    # Convert only canonical failure evidence into a non-authorizing
                    # Recovery AI diagnosis plan. Raw exception text never crosses
                    # the artifact boundary.
                    from scripts.orca_recovery_failure_evidence import build_worker_failure_diagnosis
                    from scripts.orca_recovery_diagnosis import RecoveryDiagnosisError
                    try:
                        safe["recovery_diagnosis"] = build_worker_failure_diagnosis(
                            worker_result=outcome,
                            task_id=task_id,
                            source_run_id=int(run_id),
                            source_run_attempt=run_attempt,
                            source_sha=base_sha,
                        )
                    except RecoveryDiagnosisError as exc:
                        reason = str(exc)
                        if not re.fullmatch(r"[a-z][a-z0-9_]{2,79}", reason):
                            reason = "failure_diagnosis_blocked"
                        safe["recovery_diagnosis"] = {
                            "schema_version": 1,
                            "status": "DIAGNOSIS_REQUIRES_GATE",
                            "task_id": task_id,
                            "source_run_id": int(run_id),
                            "source_run_attempt": run_attempt,
                            "source_sha": base_sha,
                            "reason_code": reason,
                            "execution_authorized": False,
                            "patch_authorized": False,
                            "hold_clear_authorized": False,
                            "merge_deploy_authorized": False,
                        }
                safe_worker_outcomes[task_id] = safe
    else:
        safe_worker_outcomes = {}
    for row in matching_receipts:
        if (
            row.get("base_sha") != base_sha
            or not isinstance(row.get("task_id"), str) or not row["task_id"]
            or not isinstance(row.get("lease_id"), str) or not row["lease_id"]
            or row.get("status") not in {"completed", "failed", "expired", "not_started"}
        ):
            raise MultiLeaseAdapterError("multi_lease_receipt_provenance_mismatch")
    return {
        "schema_version": 1,
        "source": {
            "repository": repository,
            "run_id": run_id,
            "run_attempt": run_attempt,
            "workflow": source_workflow,
            "base_sha": base_sha,
        },
        "queue": {
            "branch": queue_branch,
            "path": queue_path,
            "ref_sha": queue_ref_sha,
            "revision": queue_revision,
        },
        "results": matching_receipts,
        "worker_outcomes": safe_worker_outcomes,
        "execution_authorized": False,
        "retry_authorized": False,
        "hold_clear_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }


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
    if values.get("MAX_TASKS") not in {"1", "3"}:
        raise MultiLeaseAdapterError("worker_dispatch_requires_max_tasks_1_or_3")


def validate_budget_attestation_runtime(
    attestation: dict, *, repository: str, run_id: str,
    run_attempt: str, base_sha: str, env: dict[str, str],
) -> None:
    from scripts.orca_budget_attestation import validate_attestation

    validate_attestation(
        attestation,
        repository=repository,
        run_id=run_id,
        run_attempt=run_attempt,
        base_sha=base_sha,
    )
    # A valid zero-cost attestation for another approved local model lane
    # must not authorize this Gemma 4 E2B worker run.
    if (
        attestation.get("provider") != env.get("LOCAL_MODEL_PROVIDER")
        or attestation.get("model") != env.get("RSI_LOCAL_TASK_MODEL_NAME")
        or attestation.get("endpoint") != env.get("RSI_LOCAL_MODEL_BASE_URL")
    ):
        raise MultiLeaseAdapterError("budget_attestation_model_runtime_mismatch")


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
    source_run_attempt = values.get("GITHUB_RUN_ATTEMPT", "").strip()
    base_sha = values.get("GITHUB_SHA", "").strip()
    raw_keys = values.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "")
    if not token or not repository or not run_id or not actor or not source_run_attempt.isdigit() or int(source_run_attempt) <= 0:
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
        validate_budget_attestation_runtime(
            attestation,
            repository=repository,
            run_id=run_id,
            run_attempt=values.get("GITHUB_RUN_ATTEMPT", ""),
            base_sha=base_sha,
            env=values,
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
    try:
        requested_task_ids = json.loads(values.get("ORCA_MULTI_LEASE_TASK_IDS_JSON", ""))
    except (TypeError, ValueError):
        raise MultiLeaseAdapterError("runtime_task_ids_invalid_json") from None
    worker_count = int(values.get("MAX_TASKS", "3"))
    if (not isinstance(requested_task_ids, list) or len(requested_task_ids) != worker_count
            or any(not isinstance(task_id, str) or not task_id.strip() for task_id in requested_task_ids)
            or len(set(requested_task_ids)) != worker_count):
        raise MultiLeaseAdapterError("runtime_exact_worker_count_task_ids_required")
    queued_ids = {task.get("task_id") for task in state.get("tasks", [])
                  if task.get("status") == "queued"}
    if any(task_id not in queued_ids for task_id in requested_task_ids):
        raise MultiLeaseAdapterError("runtime_requested_task_not_queued")

    catalog_path = Path(values.get(
        "AUTONOMOUS_LOOP_TASK_CATALOG", ".github/autonomous-loop-task-catalog.json"
    ))
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise MultiLeaseAdapterError("runtime_catalog_unavailable") from None
    if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
        raise MultiLeaseAdapterError("runtime_catalog_invalid")

    # Recovery children inherit instruction text only from their exact trusted
    # parent catalog entry. Their independent v2 Ed25519 approval is verified
    # by claim_batch before any lease is created.
    catalog_by_id = {}
    for entry in catalog["tasks"]:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            if entry["id"] in catalog_by_id:
                raise MultiLeaseAdapterError("runtime_catalog_duplicate_task_id")
            catalog_by_id[entry["id"]] = entry
    queue_tasks_by_id = {
        row.get("task_id"): row for row in state["tasks"] if isinstance(row, dict)
    }
    for child_id in requested_task_ids:
        child = queue_tasks_by_id.get(child_id)
        if not isinstance(child, dict) or not child.get("recovery_parent_task_id"):
            continue
        # Resolve the root catalog entry through the durable parent chain so
        # repeated child generations remain executable without mutating the
        # trusted static catalog.
        ancestor_id = child["recovery_parent_task_id"]
        visited = {child_id}
        parent_entry = None
        while isinstance(ancestor_id, str) and ancestor_id not in visited:
            visited.add(ancestor_id)
            parent_entry = catalog_by_id.get(ancestor_id)
            if isinstance(parent_entry, dict):
                break
            ancestor = queue_tasks_by_id.get(ancestor_id)
            ancestor_id = ancestor.get("recovery_parent_task_id") if isinstance(ancestor, dict) else None
        if not isinstance(parent_entry, dict):
            raise MultiLeaseAdapterError("recovery_child_parent_catalog_missing")
        instruction = parent_entry.get("instruction")
        paths = parent_entry.get("allowed_paths")
        digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest() if isinstance(instruction, str) else ""
        if (not instruction or paths != child.get("allowed_paths")
                or digest != child.get("instruction_sha256")):
            raise MultiLeaseAdapterError("recovery_child_parent_scope_mismatch")
        catalog["tasks"].append({
            "id": child_id, "instruction": instruction,
            "allowed_paths": list(paths),
        })

    workers = [
        {
            "owner": f"github-actions:{actor}:worker-{index}",
            "run_id": f"{run_id}:{index}",
            "source_run_id": run_id,
            "source_run_attempt": int(source_run_attempt),
            "source_workflow": values.get("ORCA_SOURCE_WORKFLOW_PATH", ".github/workflows/distributed-autonomous-loop.yml"),
            "source_repository": repository,
        }
        for index in range(1, worker_count + 1)
    ]
    factory = isolated_goal_runtime_worker_factory(
        repo_root=Path(values.get("GITHUB_WORKSPACE", ".")).resolve(),
        scratch_root=Path(values.get("RUNNER_TEMP", "/tmp")) / f"orca-{worker_count}-worker",
        catalog=catalog,
    )
    result = run_parallel(
        store=store,
        workers=workers,
        catalog=catalog,
        expected_base_sha=base_sha,
        approval_verifier=build_ed25519_verifier(public_keys),
        worker_factory=factory,
        max_workers=worker_count,
        lease_seconds=900,
        task_ids=requested_task_ids,
    )
    # Export only the canonical queue receipts needed by the independent
    # failure-evidence attestor. Never export approvals, task instructions, or
    # other queue state into the run artifact.
    final_ref_sha, final_state = store.load()
    evidence_path = Path(values.get(
        "ORCA_MULTI_LEASE_EVIDENCE_PATH", "/tmp/orca-multi-lease-queue.json"
    ))
    receipts = final_state.get("results", [])
    try:
        evidence = build_receipt_evidence(
            repository=repository,
            run_id=run_id,
            run_attempt=int(source_run_attempt),
            base_sha=base_sha,
            queue_branch=branch,
            queue_path=values.get("ORCA_MULTI_LEASE_STATE_PATH", "state/multi-lease-queue.json"),
            queue_ref_sha=final_ref_sha,
            queue_revision=final_state.get("revision"),
            receipts=receipts,
            source_workflow=values.get("ORCA_SOURCE_WORKFLOW_PATH", ".github/workflows/distributed-autonomous-loop.yml"),
            expected_task_ids=requested_task_ids,
            worker_outcomes=result.get("workers"),
        )
    except MultiLeaseAdapterError as exc:
        raise MultiLeaseAdapterError(str(exc), workers_started=bool(result.get("claimed"))) from None
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(
        json.dumps(evidence, ensure_ascii=False, sort_keys=True) + "\n",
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
        # A workflow is green only when every requested worker reached the
        # independently reviewable completion state. Evidence is written first;
        # HOLD/REA-pending/failed/quarantined work must not look successful.
        workers = result.get("workers")
        if (
            result.get("status") != "FINISHED_WITH_ISOLATED_RESULTS"
            or not isinstance(workers, dict)
            or len(workers) != int(os.environ.get("MAX_TASKS", "3"))
            or any(
                not isinstance(row, dict) or row.get("status") != "REVIEW_PENDING"
                for row in workers.values()
            )
        ):
            return 81
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, MultiLeaseAdapterError) else "multi_lease_adapter_failed"
        print(json.dumps({
            "status": "BLOCKED",
            "reason_code": reason[:120],
            "workers_started": bool(getattr(exc, "workers_started", False)),
            "execution_authorized": False,
            "patch_authorized": False,
            "merge_deploy_authorized": False,
        }, sort_keys=True))
        return 80


if __name__ == "__main__":
    raise SystemExit(main())

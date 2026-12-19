"""Opt-in three-worker Goal Runtime entrypoint for the protected Orca multi-lease queue.

This entrypoint is deliberately separate from the legacy single-lease adapter.
It requires the existing workflow attestations, a protected state branch, real
Ed25519 approvals, a populated pre-created queue, and a verified runner-local
Ollama/LFM3 inference path. It never seeds approvals or applies/merges changes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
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



def build_completion_attestation_verifier(env: dict[str, str]):
    """Build the real fail-closed verifier before queue claims are attempted.

    Each task must have a supervisor-produced, signed envelope at
    ORCA_SUPERVISOR_ENVELOPE_DIR/<task_id>.json. The verifier checks the
    envelope against the live task/lease/receipt, verifies GitHub Sigstore
    claims, and atomically consumes its nonce in a durable Git ref.
    """
    from scripts.github_cli_attestation_verifier import GitHubCLIAtestationVerifier
    from scripts.github_ref_replay_guard import GitHubRefReplayGuard
    from scripts.trusted_receipt_attestation import (
        TrustedAttestationError, canonical_json_bytes, parse_envelope,
        verify_trusted_receipt_attestation,
    )

    repository = env.get("GITHUB_REPOSITORY", "").strip()
    workflow_path = env.get(
        "ORCA_ATTESTOR_WORKFLOW_PATH",
        ".github/workflows/trusted-receipt-supervisor.yml",
    ).strip()
    workflow_sha = env.get("ORCA_ATTESTOR_WORKFLOW_SHA", "").strip()
    attestor_run_id = env.get("ORCA_ATTESTOR_RUN_ID", "").strip()
    attestor_attempt = env.get("ORCA_ATTESTOR_RUN_ATTEMPT", "").strip()
    token = env.get("ORCA_REPLAY_GUARD_TOKEN", "").strip()
    anchor_sha = env.get("ORCA_REPLAY_GUARD_ANCHOR_SHA", "").strip()
    envelope_dir = Path(env.get("ORCA_SUPERVISOR_ENVELOPE_DIR", ""))
    if not repository or not workflow_sha or not re.fullmatch(r"[0-9a-f]{40}", workflow_sha):
        raise MultiLeaseAdapterError("trusted_attestor_identity_missing")
    if not attestor_run_id.isdigit() or not attestor_attempt.isdigit():
        raise MultiLeaseAdapterError("trusted_attestor_run_identity_missing")
    if not token or not re.fullmatch(r"[0-9a-f]{40}", anchor_sha):
        raise MultiLeaseAdapterError("durable_replay_guard_configuration_missing")
    if not env.get("ORCA_SUPERVISOR_ENVELOPE_DIR", "").strip():
        raise MultiLeaseAdapterError("supervisor_envelope_directory_missing")

    signature_verifier = GitHubCLIAtestationVerifier(
        repository=repository,
        workflow_path=workflow_path,
        workflow_ref="refs/heads/main",
        attestor_workflow_sha=workflow_sha,
        attestor_run_id=int(attestor_run_id),
        attestor_run_attempt=int(attestor_attempt),
    )
    replay_guard = GitHubRefReplayGuard(
        token=token, repository=repository, anchor_sha=anchor_sha,
    )

    def verify(task: dict, lease: dict, receipt: dict) -> bool:
        task_id = task.get("task_id")
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", task_id):
            raise TrustedAttestationError("runtime_task_id_invalid")
        if not isinstance(receipt, dict) or not isinstance(receipt.get("result"), dict):
            raise TrustedAttestationError("runtime_worker_receipt_invalid")
        result_bytes = canonical_json_bytes(receipt["result"])
        receipt_bytes = canonical_json_bytes(receipt)
        result_nonce = receipt["result"].get("run_nonce")
        envelope_path = envelope_dir / (task_id + ".json")
        try:
            envelope_bytes = envelope_path.read_bytes()
        except OSError:
            raise TrustedAttestationError("supervisor_envelope_unavailable") from None
        envelope = parse_envelope(envelope_bytes)
        if hashlib.sha256(result_bytes).hexdigest() != envelope["result_sha256"]:
            raise TrustedAttestationError("supervisor_result_digest_mismatch")
        if hashlib.sha256(receipt_bytes).hexdigest() != envelope["receipt_sha256"]:
            raise TrustedAttestationError("supervisor_receipt_digest_mismatch")
        identity = {
            "repository": repository,
            "workflow_path": workflow_path,
            "workflow_ref": "refs/heads/main",
            "source_sha": task.get("base_sha"),
            "run_id": int(attestor_run_id),
            "run_attempt": int(attestor_attempt),
            "task_id": task_id,
            "logical_task_id": task.get("logical_task_id"),
            "lease_id": lease.get("lease_id"),
            "owner": lease.get("owner"),
            "run_nonce": result_nonce,
        }
        if any(value is None for value in identity.values()):
            raise TrustedAttestationError("runtime_expected_identity_incomplete")
        # Digest/time fields are taken from the signed envelope only after its
        # strict schema/canonical encoding has been validated. All authority
        # and task/lease identity fields above come from trusted runtime state.
        expected = dict(envelope)
        expected.update(identity)
        verified = verify_trusted_receipt_attestation(
            envelope_bytes, expected=expected,
            signature_verifier=signature_verifier,
            replay_guard=replay_guard,
        )
        return verified.get("status") == "VERIFIED"

    return verify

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
    # Construct the production cryptographic verifier and durable replay
    # guard before run_parallel can claim any lease or start any worker.
    completion_verifier = build_completion_attestation_verifier(values)
    result = run_parallel(
        store=store,
        workers=workers,
        catalog=catalog,
        expected_base_sha=base_sha,
        approval_verifier=build_ed25519_verifier(public_keys),
        worker_factory=factory,
        max_workers=3,
        lease_seconds=900,
        completion_attestation_verifier=completion_verifier,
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

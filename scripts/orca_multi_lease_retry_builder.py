"""Build exact-source, task-bound Ed25519 retry admissions from durable evidence."""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.orca_task_approval_signer import build_signed_task_approval
from scripts.recovery_ai import RecoveryStore
from scripts.orca_failure_evidence_attestation import verify_source_three_worker_failure_attestation

LOGICAL_TASK_IDS = (
    "task-refill-cli-test-20261102",
    "catalog-exhaustion-analyzer-main-fail-closed-20261105",
    "chain-job-ai-rejects-more-than-max-results-20261127",
)
_SHA40 = re.compile(r"^[0-9a-f]{40}$")
_SHA64 = re.compile(r"^[0-9a-f]{64}$")


class RetryBuilderError(ValueError):
    """The exact source run cannot be converted into a signed retry batch."""


def _read_json(path: Path, reason: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        raise RetryBuilderError(reason) from None
    if not isinstance(value, dict):
        raise RetryBuilderError(reason)
    return value


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()


def _validate_source_parent_run(recovery: dict, *, source_run_id: str,
                               source_attempt: str, source_sha: str) -> None:
    expected = {
        "run_id": source_run_id,
        "run_attempt": int(source_attempt),
        "head_sha": source_sha,
    }
    if recovery.get("last_source_run") != expected:
        raise RetryBuilderError("retry_source_parent_run_not_canonical")


def build_retry_inputs(*, env: dict[str, str] | None = None, now=None,
                       attestation_verifier=verify_source_three_worker_failure_attestation) -> dict:
    values = dict(os.environ if env is None else env)
    source_run_id = values.get("SOURCE_RUN_ID", "").strip()
    source_attempt = values.get("SOURCE_RUN_ATTEMPT", "").strip()
    source_sha = values.get("SOURCE_SHA", "").strip()
    base_sha = values.get("GITHUB_SHA", "").strip()
    repository = values.get("GITHUB_REPOSITORY", "").strip()
    token = values.get("GH_TOKEN") or values.get("GITHUB_TOKEN")
    if (not re.fullmatch(r"[1-9][0-9]{0,19}", source_run_id)
            or not re.fullmatch(r"[1-9][0-9]{0,5}", source_attempt)
            or not _SHA40.fullmatch(source_sha)
            or not _SHA40.fullmatch(base_sha)
            or not repository or not token):
        raise RetryBuilderError("retry_source_runtime_identity_invalid")

    queue = _read_json(Path("orca-state/state/multi-lease-queue.json"), "durable_orca_queue_invalid")
    canonical = _read_json(Path("autonomous-loop-state/.autonomous-loop-state.json"),
                           "canonical_recovery_ai_ledger_invalid")
    recovery = canonical.get("recovery_ai")
    queue_tasks, queue_results = queue.get("tasks"), queue.get("results")
    if (not isinstance(recovery, dict) or recovery.get("schema_version") != 1
            or not isinstance(recovery.get("tasks"), dict) or "checkpoint" not in recovery
            or not isinstance(queue_tasks, list) or not isinstance(queue_results, list)):
        raise RetryBuilderError("canonical_retry_state_schema_invalid")
    _validate_source_parent_run(
        recovery, source_run_id=source_run_id,
        source_attempt=source_attempt, source_sha=source_sha,
    )

    catalog = _read_json(Path(values.get("AUTONOMOUS_LOOP_TASK_CATALOG",
                                         ".github/autonomous-loop-task-catalog.json")),
                         "retry_task_catalog_invalid")
    entries = {row.get("id"): row for row in catalog.get("tasks", [])
               if isinstance(row, dict) and isinstance(row.get("id"), str)}
    try:
        public_keys = json.loads(values.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", ""))
    except (TypeError, ValueError):
        raise RetryBuilderError("retry_approval_public_keys_invalid") from None
    if not isinstance(public_keys, dict) or not public_keys:
        raise RetryBuilderError("retry_approval_public_keys_invalid")
    key_id = values.get("ORCA_APPROVAL_KEY_ID", "").strip()
    private_pem = values.get("ORCA_APPROVAL_PRIVATE_KEY_PEM", "")
    if not key_id or key_id not in public_keys or not private_pem:
        raise RetryBuilderError("retry_approval_signing_key_missing")
    try:
        private_key = serialization.load_pem_private_key(private_pem.encode("utf-8"), password=None)
    except (TypeError, ValueError):
        raise RetryBuilderError("retry_approval_private_key_invalid") from None
    if not isinstance(private_key, Ed25519PrivateKey):
        raise RetryBuilderError("retry_approval_private_key_type_invalid")

    recovery_path = Path(values.get("RUNNER_TEMP", "/tmp")) / "recovery-ai-state.json"
    recovery_path.parent.mkdir(parents=True, exist_ok=True)
    recovery_path.write_text(json.dumps(recovery, ensure_ascii=False, sort_keys=True) + chr(10),
                             encoding="utf-8")
    recovery_store = RecoveryStore(recovery_path)
    current = now or datetime.now(timezone.utc)
    tasks, approvals = [], []

    for logical_id in LOGICAL_TASK_IDS:
        record = recovery["tasks"].get(logical_id)
        binding = record.get("source_failure_evidence") if isinstance(record, dict) else None
        if not isinstance(binding, dict):
            raise RetryBuilderError("retry_source_failure_evidence_missing:" + logical_id)
        lease_id = binding.get("lease_id")
        worker_run_id = binding.get("run_id")
        # Select the exact latest failed attempt bound by Recovery AI evidence.
        # Older failed attempts remain immutable and must not make retries ambiguous.
        sources = [row for row in queue_tasks if isinstance(row, dict)
                   and row.get("logical_task_id", row.get("task_id")) == logical_id
                   and row.get("status") == "failed"
                   and row.get("active_lease_id") is None
                   and row.get("base_sha") == source_sha
                   and row.get("active_lease_id") is None
                   and any(isinstance(receipt, dict)
                           and receipt.get("task_id") == row.get("task_id")
                           and receipt.get("status") == "failed"
                           and receipt.get("lease_id") == lease_id
                           and receipt.get("run_id") == worker_run_id
                           for receipt in queue_results)]
        if len(sources) != 1:
            raise RetryBuilderError("retry_source_missing_or_ambiguous:" + logical_id)
        source = sources[0]
        if source.get("active_lease_id") is not None or source.get("base_sha") != source_sha:
            raise RetryBuilderError("retry_source_identity_mismatch:" + logical_id)
        if (not isinstance(worker_run_id, str)
                or not re.fullmatch(r"[1-9][0-9]{0,19}", worker_run_id)
                or worker_run_id == source_run_id):
            raise RetryBuilderError("retry_source_worker_run_id_invalid:" + logical_id)
        receipts = [row for row in queue_results if isinstance(row, dict)
                    and row.get("task_id") == source.get("task_id")
                    and row.get("status") == "failed"
                    and row.get("lease_id") == lease_id
                    and row.get("run_id") == worker_run_id
                    and row.get("base_sha") == source_sha]
        if len(receipts) != 1:
            raise RetryBuilderError("retry_source_receipt_not_bound_to_exact_run:" + logical_id)
        receipt = receipts[0]
        digest = receipt.get("evidence_sha256")
        worker_receipt = binding.get("worker_receipt")
        if (not isinstance(digest, str) or not _SHA64.fullmatch(digest)
                or binding.get("task_id") != logical_id or binding.get("base_sha") != source_sha
                or binding.get("run_id") != worker_run_id
                or binding.get("queue_evidence_sha256") != digest
                or not isinstance(worker_receipt, dict) or _digest(worker_receipt) != digest):
            raise RetryBuilderError("retry_source_receipt_digest_mismatch:" + logical_id)
        bundle = binding.get("evidence_bundle")
        bundle_digest = binding.get("evidence_bundle_sha256")
        if (not isinstance(bundle, dict) or not isinstance(bundle_digest, str)
                or not _SHA64.fullmatch(bundle_digest) or _digest(bundle) != bundle_digest
                or bundle.get("task_id") != logical_id or bundle.get("base_sha") != source_sha):
            raise RetryBuilderError("retry_source_evidence_bundle_invalid:" + logical_id)

        attestation_verifier(
            repository=repository, source_run_id=source_run_id,
            source_run_attempt=int(source_attempt), source_run_sha=source_sha,
            worker_run_id=worker_run_id, task_id=source.get("task_id", logical_id),
            base_sha=source_sha, lease_id=lease_id,
            queue_evidence_sha256=digest, gh_token=token,
        )
        failing_tests = record.get("last_failing_tests")
        if (not isinstance(failing_tests, list)
                or any(not isinstance(item, str) or not item.strip() for item in failing_tests)):
            raise RetryBuilderError("retry_failure_test_evidence_invalid:" + logical_id)
        decision = recovery_store.issue_retry_authorization(
            logical_id, failing_tests=failing_tests, now=current, require_source_evidence=True,
        )
        if decision.authorized is not True:
            raise RetryBuilderError("retry_not_authorized:" + logical_id + ":" + decision.reason)
        entry = entries.get(logical_id)
        if not isinstance(entry, dict) or entry.get("execution_approved") is not True:
            raise RetryBuilderError("retry_catalog_task_not_approved:" + logical_id)
        instruction, allowed_paths = entry.get("instruction"), entry.get("allowed_paths")
        if not isinstance(instruction, str) or not instruction.strip():
            raise RetryBuilderError("retry_catalog_instruction_invalid:" + logical_id)
        if (not isinstance(allowed_paths, list) or not allowed_paths
                or any(not isinstance(path, str) or not path.startswith("tests/")
                       or ".." in path.split("/") or "*" in path or chr(92) in path
                       for path in allowed_paths)):
            raise RetryBuilderError("retry_catalog_scope_invalid:" + logical_id)
        instruction_sha = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
        attempt_id = "r" + uuid.uuid4().hex
        task = {
            "logical_task_id": logical_id, "source_task_id": source["task_id"],
            "source_worker_run_id": worker_run_id,
            "attempt_id": attempt_id, "retry_authorization_id": decision.authorization_id,
            "source_evidence_sha256": bundle_digest, "base_sha": base_sha,
            "failing_tests": failing_tests, "allowed_paths": allowed_paths,
            "instruction_sha256": instruction_sha,
        }
        signed_task = {
            "task_id": attempt_id, "logical_task_id": logical_id,
            "source_task_id": source["task_id"],
            "source_worker_run_id": worker_run_id,
            "retry_authorization_id": decision.authorization_id,
            "source_evidence_sha256": bundle_digest, "base_sha": base_sha,
            "allowed_paths": allowed_paths, "instruction_sha256": instruction_sha,
        }
        tasks.append(task)
        approvals.append(build_signed_task_approval(
            signed_task, private_key, key_id=key_id, ttl_seconds=1800,
        ))

    worker_run_ids = [task["source_worker_run_id"] for task in tasks]
    if len(tasks) != 3 or len(set(worker_run_ids)) != 3:
        raise RetryBuilderError("retry_source_worker_run_batch_mismatch")

    github_env = values.get("GITHUB_ENV")
    if not github_env:
        raise RetryBuilderError("retry_github_env_missing")
    with open(github_env, "a", encoding="utf-8") as output:
        output.write("ORCA_RECOVERY_AI_STATE_PATH=" + str(recovery_path.resolve()) + chr(10))
        output.write("ORCA_MULTI_LEASE_ADMISSION_MODE=retry" + chr(10))
        output.write("EXPECTED_SOURCE_RUN_IDS_JSON=" + json.dumps({
            task["logical_task_id"]: task["source_worker_run_id"] for task in tasks
        }, separators=(",", ":")) + chr(10))
        output.write("EXPECTED_SOURCE_SHA=" + source_sha + chr(10))
        output.write("ORCA_MULTI_LEASE_ADMISSION_TASKS_JSON=" +
                     json.dumps(tasks, separators=(",", ":")) + chr(10))
        output.write("ORCA_MULTI_LEASE_ADMISSION_APPROVALS_JSON=" +
                     json.dumps(approvals, separators=(",", ":")) + chr(10))
    print(json.dumps({
        "status": "SIGNED_RETRY_BATCH_READY", "source_run_id": source_run_id,
        "source_run_attempt": int(source_attempt), "task_count": len(tasks),
        "private_key_material_emitted": False,
    }, sort_keys=True))
    return {"tasks": tasks, "approvals": approvals}


def main() -> int:
    build_retry_inputs()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

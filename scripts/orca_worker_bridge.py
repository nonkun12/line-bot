"""Fail-closed bridge from Orca's durable queue to a trusted task catalog.

A task is completed only after a task-bound worker receipt passes the same
identity, Recovery AI, REA, and publication-gate checks as Goal Runtime.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Callable


class OrcaWorkerBridgeError(RuntimeError):
    """A claimed Orca task cannot safely be handed to the worker."""


def resolve_claimed_instruction(
    task: dict[str, Any],
    catalog: dict[str, Any],
    *,
    expected_base_sha: str,
) -> tuple[str, list[str]]:
    """Resolve one task from the trusted catalog and verify its signed identity."""
    if not isinstance(task, dict) or not isinstance(catalog, dict):
        raise OrcaWorkerBridgeError("task_or_catalog_invalid")
    if (
        not isinstance(expected_base_sha, str)
        or len(expected_base_sha) != 40
        or any(char not in "0123456789abcdef" for char in expected_base_sha)
    ):
        raise OrcaWorkerBridgeError("expected_base_sha_invalid")
    if task.get("base_sha") != expected_base_sha:
        raise OrcaWorkerBridgeError("task_base_sha_mismatch")

    task_id = task.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise OrcaWorkerBridgeError("task_id_invalid")
    entries = catalog.get("tasks")
    if not isinstance(entries, list):
        raise OrcaWorkerBridgeError("catalog_tasks_invalid")
    matches = [
        item for item in entries
        if isinstance(item, dict) and item.get("id") == task_id
    ]
    if len(matches) != 1:
        raise OrcaWorkerBridgeError("catalog_task_missing_or_ambiguous")
    entry = matches[0]
    instruction = entry.get("instruction")
    catalog_paths = entry.get("allowed_paths")
    task_paths = task.get("allowed_paths")
    if not isinstance(instruction, str) or not instruction.strip():
        raise OrcaWorkerBridgeError("catalog_instruction_invalid")
    if (
        not isinstance(catalog_paths, list)
        or not catalog_paths
        or not isinstance(task_paths, list)
        or task_paths != catalog_paths
    ):
        raise OrcaWorkerBridgeError("task_path_scope_mismatch")
    for path in catalog_paths:
        if (
            not isinstance(path, str)
            or not path.startswith("tests/")
            or ".." in path.split("/")
            or "*" in path
            or "\\" in path
        ):
            raise OrcaWorkerBridgeError("test_scope_only")

    expected_digest = task.get("instruction_sha256")
    actual_digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
    if (
        not isinstance(expected_digest, str)
        or len(expected_digest) != 64
        or expected_digest != actual_digest
    ):
        raise OrcaWorkerBridgeError("instruction_digest_mismatch")
    return instruction, list(catalog_paths)


def validate_worker_receipt(
    task: dict[str, Any],
    receipt: Any,
) -> dict[str, Any]:
    """Require an identity-bound, independently gated Goal Runtime result."""
    if not isinstance(task, dict) or not isinstance(receipt, dict):
        raise OrcaWorkerBridgeError("worker_receipt_invalid")
    task_id = task.get("task_id")
    base_sha = task.get("base_sha")
    instruction_sha256 = task.get("instruction_sha256")
    allowed_paths = task.get("allowed_paths")
    if (
        receipt.get("task_id") != task_id
        or receipt.get("base_sha") != base_sha
        or receipt.get("instruction_sha256") != instruction_sha256
        or receipt.get("allowed_paths") != allowed_paths
    ):
        raise OrcaWorkerBridgeError("worker_receipt_identity_mismatch")

    result = receipt.get("result")
    if not isinstance(result, dict):
        raise OrcaWorkerBridgeError("worker_result_missing")
    if (
        result.get("task_id") != task_id
        or result.get("status") not in {"PASS", "NO_CHANGE"}
        or result.get("exit_code") != 0
        or result.get("base_sha") != base_sha
    ):
        raise OrcaWorkerBridgeError("worker_result_not_successful")
    produced_sha = result.get("produced_sha")
    if not isinstance(produced_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", produced_sha):
        raise OrcaWorkerBridgeError("worker_result_identity_invalid")
    nonce = result.get("run_nonce")
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise OrcaWorkerBridgeError("worker_result_nonce_invalid")

    recovery = result.get("recovery_ai")
    tower = result.get("control_tower")
    orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
    rea_artifact = result.get("rea_artifact")
    if not isinstance(recovery, dict) or recovery.get("recorded") is not True:
        raise OrcaWorkerBridgeError("worker_recovery_evidence_missing")
    if not isinstance(orchestration, dict) or orchestration.get("allow_continue") is not True:
        raise OrcaWorkerBridgeError("worker_control_tower_blocked")
    if not isinstance(rea_artifact, dict) or rea_artifact.get("status") not in {"PASS", "NO_CHANGE"}:
        raise OrcaWorkerBridgeError("worker_rea_evidence_missing")
    try:
        from scripts.rea_control_tower_adapter import publish_row_has_valid_gates
        gates_valid = publish_row_has_valid_gates(result, expected_sha=base_sha)
    except Exception:
        gates_valid = False
    if gates_valid is not True:
        raise OrcaWorkerBridgeError("worker_publish_gates_invalid")
    return result


class OrcaWorkerBridge:
    """Claim one approved task and complete it only after verified worker evidence."""

    def __init__(self, *, runtime, worker: Callable[[str, list[str]], dict[str, Any]]):
        if not callable(worker) and not callable(getattr(worker, "run_claimed_task", None)):
            raise ValueError("worker_callback_required")
        self.runtime = runtime
        self.worker = worker

    def run_one(
        self,
        *,
        owner: str,
        run_id: str,
        expected_base_sha: str,
        catalog: dict[str, Any],
        now=None,
    ) -> dict[str, Any]:
        preflight_result: dict[str, Any] = {}

        def validate_before_claim(candidate: dict[str, Any]) -> bool:
            instruction, paths = resolve_claimed_instruction(
                candidate, catalog, expected_base_sha=expected_base_sha,
            )
            preflight_result["instruction"] = instruction
            preflight_result["allowed_paths"] = paths
            return True

        # Catalog identity, base SHA, instruction digest, and path scope are
        # checked inside the queue read/transition, before attempts or lease.
        _, task = self.runtime.claim(
            owner=owner, run_id=run_id, task_validator=validate_before_claim, now=now,
        )
        task_id = task.get("task_id")
        try:
            instruction = preflight_result["instruction"]
            allowed_paths = preflight_result["allowed_paths"]
            task_worker = getattr(self.worker, "run_claimed_task", None)
            if callable(task_worker):
                receipt = task_worker(
                    task=task,
                    instruction=instruction,
                    allowed_paths=allowed_paths,
                )
            else:
                receipt = self.worker(instruction, allowed_paths)
            result = validate_worker_receipt(task, receipt)
            self.runtime.complete(
                task_id=task_id, owner=owner, run_id=run_id, now=now,
            )
            return {
                "status": "COMPLETED",
                "task_id": task_id,
                "instruction_sha256": task["instruction_sha256"],
                "allowed_paths": allowed_paths,
                "result_status": result["status"],
                "produced_sha": result["produced_sha"],
                "run_nonce": result["run_nonce"],
            }
        except Exception:
            # Never leave a task claimed after verification/worker errors.
            # Automatic retry remains disabled until worker idempotency is proven.
            try:
                self.runtime.fail(
                    task_id=task_id, owner=owner, run_id=run_id,
                    retryable=False, now=now,
                )
            except Exception:
                pass
            raise

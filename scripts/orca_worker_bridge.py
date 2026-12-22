"""Fail-closed bridge from Orca's durable queue to a trusted task catalog.

A task is completed only after a task-bound worker receipt passes the same
identity, Recovery AI, REA, and publication-gate checks as Goal Runtime.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Callable

from scripts.orca_multi_lease_queue import logical_task_id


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
    # Retries carry a unique attempt identity; catalog binding always uses the
    # stable logical task id so worker validation cannot be redirected.
    catalog_task_id = logical_task_id(task)
    entries = catalog.get("tasks")
    if not isinstance(entries, list):
        raise OrcaWorkerBridgeError("catalog_tasks_invalid")
    matches = [
        item for item in entries
        if isinstance(item, dict) and item.get("id") == catalog_task_id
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
    status = result.get("status")
    exit_code = result.get("exit_code")
    if (
        result.get("task_id") != task_id
        or status not in {"PASS", "NO_CHANGE", "FAIL", "TIMEOUT"}
        or type(exit_code) is not int
        or result.get("base_sha") != base_sha
        or (status in {"PASS", "NO_CHANGE"} and exit_code != 0)
        or (status in {"FAIL", "TIMEOUT"} and exit_code == 0)
    ):
        raise OrcaWorkerBridgeError("worker_result_status_or_identity_invalid")
    produced_sha = result.get("produced_sha")
    if not isinstance(produced_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", produced_sha):
        raise OrcaWorkerBridgeError("worker_result_identity_invalid")
    nonce = result.get("run_nonce")
    if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce):
        raise OrcaWorkerBridgeError("worker_result_nonce_invalid")

    recovery = result.get("recovery_ai")
    tower = result.get("control_tower")
    orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
    rea = result.get("rea")
    if not isinstance(recovery, dict) or recovery.get("recorded") is not True:
        raise OrcaWorkerBridgeError("worker_recovery_evidence_missing")
    if not isinstance(tower, dict) or tower.get("recorded") is not True or not isinstance(orchestration, dict):
        raise OrcaWorkerBridgeError("worker_control_tower_evidence_missing")
    if not isinstance(rea, dict) or rea.get("gate") != "PASS" or rea.get("mode") != "OBSERVE_ONLY" or rea.get("target_sha") != base_sha:
        raise OrcaWorkerBridgeError("worker_read_only_rea_evidence_missing")
    if any(rea.get(key) is not False for key in (
        "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
    )):
        raise OrcaWorkerBridgeError("worker_read_only_rea_authority_invalid")
    if status in {"PASS", "NO_CHANGE"}:
        if orchestration.get("allow_continue") is not True:
            raise OrcaWorkerBridgeError("worker_control_tower_blocked")
        rea_artifact = result.get("rea_artifact")
        if not isinstance(rea_artifact, dict) or rea_artifact.get("status") not in {"PASS", "NO_CHANGE"}:
            raise OrcaWorkerBridgeError("worker_rea_evidence_missing")
    else:
        if orchestration.get("allow_continue") is not False or orchestration.get("task_id") != task_id:
            raise OrcaWorkerBridgeError("worker_failure_control_tower_evidence_invalid")
        approval = result.get("execution_approval")
        if (
            not isinstance(approval, dict) or approval.get("gate") != "PASS"
            or approval.get("execution_authorized") is not True
            or approval.get("task_id") != task_id or approval.get("base_sha") != base_sha
        ):
            raise OrcaWorkerBridgeError("worker_failure_execution_approval_missing")
        decision = recovery.get("decision")
        if not isinstance(decision, dict) or decision.get("task_id") != task_id or decision.get("action") not in {"RETRY", "REPAIR_ONCE", "HOLD", "STOP_FAIL_CLOSED"}:
            raise OrcaWorkerBridgeError("worker_failure_recovery_decision_invalid")
        if decision.get("action") == "RETRY" and orchestration.get("retry_executed") is not False:
            raise OrcaWorkerBridgeError("worker_failure_control_tower_evidence_invalid")
    # Publication gates are terminal-success checks. Failure receipts have
    # already passed the task-bound read-only REA and Recovery AI/Control Tower
    # checks above; applying the PASS-only predicate would reject every FAIL.
    if status in {"PASS", "NO_CHANGE"}:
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
        _, claimed_state = self.runtime.store.load()
        lease = claimed_state.get("active_lease")
        if not isinstance(lease, dict) or lease.get("task_id") != task_id or lease.get("owner") != owner or lease.get("run_id") != run_id:
            raise OrcaWorkerBridgeError("claimed_lease_identity_unavailable")
        try:
            source_attempt = int(__import__("os").environ.get("GITHUB_RUN_ATTEMPT", "1"))
        except (TypeError, ValueError):
            raise OrcaWorkerBridgeError("source_run_attempt_invalid") from None
        if source_attempt <= 0:
            raise OrcaWorkerBridgeError("source_run_attempt_invalid")
        task["orca_lease"] = {
            "lease_id": lease.get("lease_id"),
            "owner": owner,
            "run_id": run_id,
            "expires_at": lease.get("expires_at"),
            "source_run_attempt": source_attempt,
        }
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
            provisional = receipt.get("result") if isinstance(receipt, dict) else None
            if (
                isinstance(receipt, dict)
                and receipt.get("task_id") == task_id
                and receipt.get("base_sha") == task.get("base_sha")
                and receipt.get("instruction_sha256") == task.get("instruction_sha256")
                and receipt.get("allowed_paths") == task.get("allowed_paths")
                and isinstance(provisional, dict)
                and provisional.get("task_id") == task_id
                and provisional.get("base_sha") == task.get("base_sha")
                and provisional.get("status") == "BLOCKED"
                and provisional.get("finalization_state") == "PROVISIONAL"
                and provisional.get("failure_reason") == "rea_artifact_hold"
                and provisional.get("orca_lease") == task.get("orca_lease")
            ):
                produced_sha = provisional.get("produced_sha")
                nonce = provisional.get("run_nonce")
                if (
                    not isinstance(produced_sha, str)
                    or not re.fullmatch(r"[0-9a-f]{40}", produced_sha)
                    or not isinstance(nonce, str)
                    or not re.fullmatch(r"[0-9a-f]{32}", nonce)
                ):
                    raise OrcaWorkerBridgeError("provisional_candidate_identity_invalid")
                return {
                    "status": "PROVISIONAL_PENDING_REA",
                    "task_id": task_id,
                    "base_sha": task["base_sha"],
                    "produced_sha": produced_sha,
                    "run_nonce": nonce,
                    "lease_id": task["orca_lease"]["lease_id"],
                    "independent_verification_required": True,
                    "completion_authorized": False,
                    "execution_authorized": False,
                    "patch_authorized": False,
                    "hold_clear_authorized": False,
                    "merge_deploy_authorized": False,
                }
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


    def finalize_verified_handoff_pending_review(
        self,
        *,
        task: dict[str, Any],
        candidate_evidence: str,
        handoff: dict[str, Any],
        receipt: dict[str, Any],
        diff_scan: dict[str, Any],
        verification_run: dict[str, Any],
        owner: str,
        run_id: str,
        now=None,
    ) -> dict[str, Any]:
        """Bind the exact independent REA handoff to the live Orca lease.

        This deliberately advances only to review_pending. It never marks the
        task done, clears Recovery HOLD, resumes execution, or grants authority.
        """
        from datetime import datetime, timezone
        from scripts.rea_handoff_evidence import (
            validate_candidate_row_identity,
            validate_independent_diff_evidence,
            validate_orca_lease_binding,
        )

        if not isinstance(task, dict) or not isinstance(handoff, dict):
            raise OrcaWorkerBridgeError("rea_handoff_shape_invalid")
        try:
            rows = [
                __import__("json").loads(line)
                for line in candidate_evidence.splitlines()
                if line.strip()
            ]
            if len(rows) != 1 or not isinstance(rows[0], dict):
                raise ValueError("candidate_evidence_not_single_task")
            candidate = rows[0]
            base_sha = task.get("base_sha")
            target_sha = candidate.get("produced_sha")
            source_run_id = handoff.get("source_run_id")
            source_attempt = handoff.get("source_run_attempt")
            if (
                handoff.get("schema_version") != 1
                or handoff.get("gate") != "REVIEW_REQUIRED"
                or handoff.get("reason_code") != "independent_diff_scan_passed_human_review_required"
                or handoff.get("task_id") != task.get("task_id")
                or handoff.get("base_sha") != base_sha
                or handoff.get("produced_sha") != target_sha
                or handoff.get("run_nonce") != candidate.get("run_nonce")
                or type(source_run_id) is not int or source_run_id <= 0
                or type(source_attempt) is not int or source_attempt <= 0
                or str(source_run_id) != run_id
                or handoff.get("candidate_branch") != f"rea-candidate/{source_run_id}"
                or type(handoff.get("verification_run_id")) is not int
                or handoff["verification_run_id"] <= 0
                or type(handoff.get("verification_run_attempt")) is not int
                or handoff["verification_run_attempt"] <= 0
                or handoff.get("test_outcome") != "SUCCESS"
                or handoff.get("risk") != "LOW"
                or any(handoff.get(key) is not False for key in (
                    "execution_authorized", "patch_authorized",
                    "hold_clear_authorized", "merge_deploy_authorized",
                ))
            ):
                raise ValueError("rea_handoff_identity_or_gate_invalid")
            candidate_digest = hashlib.sha256(candidate_evidence.encode("utf-8")).hexdigest()
            receipt_digest = hashlib.sha256(
                __import__("json").dumps(
                    receipt, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()
            verification_digest = validate_independent_diff_evidence(
                receipt, diff_scan, verification_run,
                expected_run_id=handoff["verification_run_id"],
                expected_base_sha=base_sha,
                expected_target_sha=target_sha,
            )
            if (
                handoff.get("candidate_evidence_sha256") != candidate_digest
                or handoff.get("receipt_sha256") != receipt_digest
                or handoff.get("diff_scan_sha256") != verification_digest
                or handoff.get("diff_sha256") != diff_scan.get("diff_sha256")
                or verification_run.get("run_attempt") != handoff.get("verification_run_attempt")
            ):
                raise ValueError("rea_handoff_digest_or_attempt_mismatch")
            nonce = validate_candidate_row_identity(
                candidate, expected_base_sha=base_sha, expected_target_sha=target_sha,
            )
            if (
                candidate.get("task_id") != task.get("task_id")
                or candidate.get("run_nonce") != nonce
                or candidate.get("orca_lease") is None
            ):
                raise ValueError("rea_candidate_task_binding_invalid")
            _, queue_state = self.runtime.store.load()
            lease_binding = validate_orca_lease_binding(
                {
                    **candidate,
                    "source_run_id": source_run_id,
                    "source_run_attempt": source_attempt,
                },
                queue_state,
                now=now or datetime.now(timezone.utc),
            )
            if (
                handoff.get("lease_binding") != lease_binding
                or lease_binding.get("task_id") != task.get("task_id")
                or lease_binding.get("lease_owner") != owner
                or lease_binding.get("lease_run_id") != run_id
            ):
                raise ValueError("rea_handoff_lease_binding_mismatch")
            evidence = {
                "source_run_id": source_run_id,
                "source_run_attempt": source_attempt,
                "produced_sha": target_sha,
                "run_nonce": nonce,
                "candidate_branch": handoff["candidate_branch"],
                "verification_run_id": handoff["verification_run_id"],
                "verification_run_attempt": handoff["verification_run_attempt"],
                "candidate_evidence_sha256": candidate_digest,
                "receipt_sha256": receipt_digest,
                "diff_scan_sha256": verification_digest,
                "diff_sha256": diff_scan["diff_sha256"],
                "risk": "LOW",
                "test_outcome": "SUCCESS",
                "lease_id": lease_binding["lease_id"],
            }
            self.runtime.mark_review_pending(
                task_id=task["task_id"], owner=owner, run_id=run_id,
                evidence=evidence, now=now,
            )
            return {
                "status": "VERIFIED_PENDING_REVIEW",
                "task_id": task["task_id"],
                "produced_sha": target_sha,
                "verification_run_id": handoff["verification_run_id"],
                "human_review_required": True,
                "completion_authorized": False,
                "execution_authorized": False,
                "patch_authorized": False,
                "hold_clear_authorized": False,
                "recovery_ai_resume_authorized": False,
                "merge_deploy_authorized": False,
            }
        except OrcaWorkerBridgeError:
            raise
        except Exception as exc:
            raise OrcaWorkerBridgeError(
                "rea_handoff_rejected:" + str(exc)[:80]
            ) from None

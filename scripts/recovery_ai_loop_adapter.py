"""Bridge sanitized distributed-loop results into deterministic Recovery AI.

This adapter records decisions only. It never reruns tasks, applies patches, or
changes the existing loop's fail-closed stop behavior. Optional RAG history is
advisory only: it never changes Recovery AI decisions.
"""
from __future__ import annotations

from dataclasses import asdict
import hashlib
import os
from pathlib import Path
import re
from typing import Any

from scripts.recovery_ai import MAX_TRANSIENT_RETRIES, RecoveryStore, failure_fingerprint
from core.loop_failure_codes import extract_safe_failure_code, failure_code_category, is_safe_failure_code


def _failure_provenance(result: dict[str, Any]) -> dict[str, Any] | None:
    """Build a minimal, secret-free link from a Recovery AI HOLD to its source run."""
    raw_run_id = os.environ.get("GITHUB_RUN_ID", "")
    raw_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", raw_run_id) or not re.fullmatch(r"[1-9][0-9]{0,5}", raw_attempt):
        return None
    provenance: dict[str, Any] = {
        "source_run_id": int(raw_run_id),
        "source_run_attempt": int(raw_attempt),
    }
    workflow_ref = os.environ.get("GITHUB_WORKFLOW_REF", "")
    if re.fullmatch(r"[A-Za-z0-9_./@-]{1,300}", workflow_ref):
        provenance["source_workflow_ref"] = workflow_ref
    status = result.get("status")
    if isinstance(status, str) and status.upper() in {"FAIL", "BLOCKED", "STOPPED", "TIMEOUT"}:
        provenance["result_status"] = status.upper()
    exit_code = result.get("exit_code")
    if type(exit_code) is int and exit_code != 0:
        provenance["exit_code"] = exit_code
    failure_code = result.get("failure_code")
    if is_safe_failure_code(failure_code):
        provenance["failure_code"] = failure_code
    reason = result.get("failure_reason")
    if isinstance(reason, str) and reason:
        provenance["failure_reason_sha256"] = hashlib.sha256(reason.encode("utf-8")).hexdigest()
    for key in ("base_sha", "produced_sha"):
        value = result.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value):
            provenance[key] = value
    return provenance


def _category(result: dict[str, Any]) -> str:
    raw_reason = result.get("failure_reason", "")
    reason = raw_reason.lower() if isinstance(raw_reason, str) else ""
    raw_status = result.get("status", "")
    status = raw_status.upper() if isinstance(raw_status, str) else ""
    failure_code_present = "failure_code" in result
    failure_code = result.get("failure_code")

    # Security evidence outranks task-planning codes and generic failure labels.
    if any(token in reason for token in (
        "sha_mismatch", "nonce_mismatch", "outside_allowed_paths",
        "protected_file", "change_outside_selected_file",
        "existing_test_modified", "security",
    )):
        return "security_violation"

    # A supplied but malformed/unrecognized code is invalid evidence, never
    # silently downgraded to the repairable "unknown" category.
    if failure_code_present and not is_safe_failure_code(failure_code):
        return "invalid_evidence"
    if failure_code_present:
        category = failure_code_category(failure_code)
        if category is not None and status in {"FAIL", "BLOCKED", "STOPPED"}:
            return category
        if status not in {"FAIL", "BLOCKED", "STOPPED"}:
            return "invalid_evidence"
    if not failure_code_present and status in {"FAIL", "BLOCKED", "STOPPED"}:
        inferred_code = extract_safe_failure_code(raw_reason)
        inferred_category = failure_code_category(inferred_code)
        if inferred_category is not None:
            return inferred_category

    if status == "TIMEOUT" or "timeout" in reason:
        return "timeout"
    if status in {"BLOCKED", "STOPPED"}:
        return "invalid_evidence"
    if any(token in reason for token in ("evidence", "summary_missing", "summary_invalid")):
        return "invalid_evidence"
    if status == "FAIL" and any(token in reason for token in ("pytest", "test_regression")):
        return "test_regression"
    if any(token in reason for token in ("crash", "process")):
        return "process_crash"
    return "unknown"


def _has_verified_run_identity(result: dict[str, Any], status: str) -> bool:
    """Require fresh per-run identifiers before a success can reset failure state."""
    base_sha = str(result.get("base_sha", ""))
    produced_sha = str(result.get("produced_sha", ""))
    run_nonce = str(result.get("run_nonce", ""))
    if not re.fullmatch(r"[0-9a-f]{40}", base_sha):
        return False
    if not re.fullmatch(r"[0-9a-f]{40}", produced_sha):
        return False
    if not re.fullmatch(r"[0-9a-f]{32}", run_nonce):
        return False
    if status == "NO_CHANGE" and base_sha != produced_sha:
        return False
    return True


def _attach_rag_advisory(
    outcome: dict[str, Any], *, task_id: str, status: str, category: str
) -> dict[str, Any]:
    """Record/search sanitized RAG history when configured; never affect the decision."""
    db_path = os.environ.get("RECOVERY_RAG_DB_PATH", "").strip()
    if not db_path:
        return outcome
    namespace = os.environ.get("RECOVERY_RAG_NAMESPACE", "distributed-loop").strip()
    if not namespace:
        outcome["recovery_rag"] = {"recorded": False, "error": "invalid_namespace"}
        return outcome
    try:
        from scripts.recovery_rag import record_outcome, search_prior_outcomes

        fingerprint = failure_fingerprint(task_id, category, ())
        # Read only a small, sanitized summary. Retrieved text is never executed
        # or passed to the repair path as instructions.
        prior = search_prior_outcomes(
            db_path, namespace=namespace, query=category, limit=5
        )
        record_outcome(
            db_path,
            namespace=namespace,
            task_id=task_id,
            status=status if status in {"PASS", "NO_CHANGE", "FAIL", "TIMEOUT", "STOPPED", "BLOCKED"} else "BLOCKED",
            category=category,
            fingerprint=fingerprint,
        )
        outcome["recovery_rag"] = {
            "recorded": True,
            "prior_matches": len(prior),
            "prior_statuses": sorted({
                item.get("metadata", {}).get("status", "")
                for item in prior
                if item.get("metadata", {}).get("status")
            }),
            "scope": "current_database",
        }
    except Exception as exc:
        # RAG is non-authoritative. Preserve the already-persisted Recovery AI
        # decision and expose only the exception class, never its raw message.
        outcome["recovery_rag"] = {
            "recorded": False,
            "error": type(exc).__name__,
        }
    return outcome


def record_loop_outcome(
    state_path: str | Path,
    result: dict[str, Any],
    *,
    transient_attempt: int = 1,
    defer_persistence: bool = False,
) -> dict[str, Any]:
    """Persist a terminal outcome, or emit non-persistent provisional REA evidence."""
    if not isinstance(result, dict):
        raise ValueError("loop result must be an object")
    if type(transient_attempt) is not int or not 1 <= transient_attempt <= MAX_TRANSIENT_RETRIES + 1:
        raise ValueError("transient attempt is outside the bounded retry policy")
    task_id = str(result.get("task_id", "")).strip()
    if not task_id:
        # Synthetic queue/incident summaries are not task outcomes.
        return {"recorded": False, "reason": "no_task_id"}
    if defer_persistence:
        rea = result.get("rea_artifact")
        if (
            result.get("status") != "BLOCKED"
            or result.get("failure_reason") != "rea_artifact_hold"
            or type(result.get("exit_code")) is not int or result.get("exit_code") != 1
            or not isinstance(rea, dict)
            or rea.get("status") != "HOLD"
            or rea.get("reason_code") != "verification_incomplete"
            or not _has_verified_run_identity(result, "BLOCKED")
        ):
            raise ValueError("deferred Recovery AI persistence requires an exact provisional REA candidate")
        return {
            "recorded": False,
            "status": "PENDING_VERIFICATION",
            "reason": "awaiting_independent_verification",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }
    store = RecoveryStore(state_path)
    status = str(result.get("status", "")).upper()
    failure_reason = str(result.get("failure_reason", "")).strip().lower()
    # A preflight authorization denial or launch-time HEAD race means no task
    # actually ran. Record it in the loop report, but do not count it as a task
    # failure or trip Recovery AI's repeated-failure HOLD circuit breaker.
    if status == "BLOCKED" and (
        failure_reason.startswith("control_tower_gate:")
        or failure_reason.startswith("control_tower_rea:")
        or failure_reason == "control_tower_head_changed"
        or (
            failure_reason == "model_provider_gate:local_adapter_unavailable"
            and type(result.get("exit_code")) is int
            and result["exit_code"] == 83
            and isinstance(result.get("gate_evidence"), dict)
            and result["gate_evidence"].get("gate") == "BLOCKED"
            and result["gate_evidence"].get("gate_name") == "model_provider"
            and result["gate_evidence"].get("reason_code") == "local_adapter_unavailable"
            and result["gate_evidence"].get("exit_code") == 83
            and all(result["gate_evidence"].get(key) is False for key in (
                "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
            ))
        )
        or (
            failure_reason.startswith("guarded_runtime_gate:")
            and type(result.get("exit_code")) is int
            and result["exit_code"] in {81, 82}
            and isinstance(result.get("gate_evidence"), dict)
            and result["gate_evidence"].get("gate") == "BLOCKED"
            and result["gate_evidence"].get("gate_name") == {
                81: "execution_approval", 82: "emergency_stop"
            }[result["exit_code"]]
            and result["gate_evidence"].get("exit_code") == result["exit_code"]
            and isinstance(result["gate_evidence"].get("reason_code"), str)
            and bool(result["gate_evidence"]["reason_code"].strip())
            and failure_reason == (
                "guarded_runtime_gate:"
                + result["gate_evidence"]["gate_name"]
                + ":"
                + result["gate_evidence"]["reason_code"]
            )
            and all(result["gate_evidence"].get(key) is False for key in (
                "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
            ))
        )
    ):
        return {
            "recorded": False,
            "reason": "preflight_blocked_not_task_failure",
        }
    # Operator-requested stops are control-flow outcomes, not task failures.
    # Do not create a Recovery AI HOLD merely because the operator stopped a run.
    if failure_reason.startswith("stop_requested") and "failure_code" not in result:
        return {"recorded": False, "reason": "operator_stop_not_task_failure"}

    run_identity_verified = _has_verified_run_identity(result, status)
    success_like = status in {"PASS", "NO_CHANGE"}
    supplied_failure_code = "failure_code" in result
    if success_like and (
        supplied_failure_code
        or type(result.get("exit_code")) is not int
        or result.get("exit_code") != 0
        or not run_identity_verified
    ):
        decision = store.record_failure(task_id, "invalid_evidence", ())
        # Invalid run identity must invalidate the task result itself; logging a
        # HOLD decision while leaving status=PASS could falsely complete a task.
        result["status"] = "FAIL"
        result["exit_code"] = 1
        result["failure_reason"] = "recovery_ai_invalid_evidence"
        result["failure_code"] = "invalid_failure_code_evidence"
        outcome = {"recorded": True, "status": "FAIL", "decision": asdict(decision)}
        return _attach_rag_advisory(
            outcome, task_id=task_id, status="FAIL", category="invalid_evidence"
        )

    verified_success = (
        status == "PASS"
        and type(result.get("exit_code")) is int
        and result.get("exit_code") == 0
        and run_identity_verified
        and not result.get("failure_reason")
    )
    if verified_success:
        evidence = {
            "task_id": task_id,
            "base_sha": result["base_sha"],
            "produced_sha": result["produced_sha"],
            "run_nonce": result["run_nonce"],
        }
        store.record_success(task_id, verified=True, evidence=evidence)
        persisted = store.task_status(task_id).get("last_success_evidence")
        if persisted != evidence:
            raise RuntimeError("recovery_ai_persisted_evidence_mismatch")
        return _attach_rag_advisory(
            {"recorded": True, "status": status, "verified": True, "evidence": persisted},
            task_id=task_id, status=status, category="unknown",
        )
    if (
        status == "NO_CHANGE"
        and type(result.get("exit_code")) is int
        and result.get("exit_code") == 0
        and result.get("failure_reason") in {"", "no_change"}
        and run_identity_verified
    ):
        # NO_CHANGE is a verified terminal observation, not a success signal:
        # do not reset failure counters, clear HOLD, or write success evidence.
        evidence = {
            "task_id": task_id,
            "base_sha": result["base_sha"],
            "produced_sha": result["produced_sha"],
            "run_nonce": result["run_nonce"],
        }
        return _attach_rag_advisory(
            {
                "recorded": True,
                "status": "NO_CHANGE",
                "verified": True,
                "evidence": evidence,
                "state_updated": False,
            },
            task_id=task_id, status="NO_CHANGE", category="unknown",
        )

    category = _category(result)
    supplied_code = result.get("failure_code")
    if "failure_code" in result and not is_safe_failure_code(supplied_code):
        # Replace malformed evidence with a canonical marker; never persist caller text.
        result["failure_code"] = "invalid_failure_code_evidence"
        supplied_code = result["failure_code"]
    failure_code = (
        supplied_code if is_safe_failure_code(supplied_code)
        else extract_safe_failure_code(result.get("failure_reason"))
        if "failure_code" not in result else None
    )
    decision = store.record_failure(
        task_id, category, (), transient_attempt=transient_attempt,
        failure_code=failure_code,
        failure_provenance=_failure_provenance(result),
    )
    return _attach_rag_advisory(
        {"recorded": True, "status": status, "decision": asdict(decision)},
        task_id=task_id, status=status, category=category,
    )

"""Fail-closed bridge from isolated multi-lease failures to Recovery AI diagnosis.

Only canonical failure codes and bounded test identifiers cross this boundary.
Raw exception text, logs, and arbitrary worker output are never forwarded.
The resulting plan is advisory and grants no execution or patch authority.
"""
from __future__ import annotations

from typing import Any

from core.loop_failure_codes import is_safe_failure_code
from scripts.orca_recovery_diagnosis import (
    RecoveryDiagnosisError,
    build_root_cause_repair_plan,
)


def build_worker_failure_diagnosis(
    *,
    worker_result: dict[str, Any],
    task_id: str,
    source_run_id: int,
    source_run_attempt: int,
    source_sha: str,
) -> dict[str, Any]:
    """Convert one isolated worker failure into a validated diagnosis plan.

    The worker result may expose a canonical failure code directly or inside
    worker_diagnostic. Test identifiers are accepted only from the diagnostic
    field and are validated by the downstream diagnosis contract.
    """
    if not isinstance(worker_result, dict) or worker_result.get("status") != "FAILED":
        raise RecoveryDiagnosisError("worker_failure_result_required")

    diagnostic = worker_result.get("worker_diagnostic")
    if diagnostic is None:
        diagnostic = {}
    if not isinstance(diagnostic, dict):
        raise RecoveryDiagnosisError("worker_diagnostic_shape_invalid")

    candidates = (
        diagnostic.get("failure_code"),
        worker_result.get("failure_reason_code"),
    )
    failure_code = next((value for value in candidates if is_safe_failure_code(value)), None)
    if failure_code is None:
        raise RecoveryDiagnosisError("worker_failure_code_not_allowlisted")

    failing_tests = diagnostic.get("failing_tests", [])
    evidence = {
        "task_id": task_id,
        "source_run_id": source_run_id,
        "source_run_attempt": source_run_attempt,
        "source_sha": source_sha,
        "failure_code": failure_code,
        "failing_tests": failing_tests,
    }
    return build_root_cause_repair_plan(evidence)


__all__ = ["build_worker_failure_diagnosis"]

"""Fail-closed compatibility entrypoint for the retired local 3-worker adapter.

Production three-worker execution is owned by the independent GitHub Actions
parent/child workflow and its OIDC-attested evidence protocol. This adapter
must never fabricate worker identities or invoke the legacy thread-pool runner.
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
    validate_environment(os.environ if env is None else env)
    raise MultiLeaseAdapterError("independent_worker_jobs_not_implemented")


def main() -> int:
    try:
        result = run_three_workers()
        output_path = Path(os.environ.get(
            "ORCA_MULTI_LEASE_RESULTS_PATH", "/tmp/orca-multi-lease-results.json"
        ))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(result, ensure_ascii=False, sort_keys=True) + "\\n",
            encoding="utf-8",
        )
        print(json.dumps({
            "status": result.get("status"),
            "claimed": result.get("claimed"),
            "workers": {},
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

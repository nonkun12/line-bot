"""Verify the GitHub-hosted runner lane without booting a model in the parent."""
from __future__ import annotations

import json
import os
from pathlib import Path

from scripts.orca_budget_attestation import _repository_private
from scripts.github_actions_billing_guard import evaluate_actions_billing_guard


class RunnerBillingGuardError(ValueError):
    """The parent orchestrator cannot prove an eligible free runner."""


def build_runner_guard(
    *, repository: str, repository_private: bool, runner_label: str,
    owner_confirmed: str, run_id: str, run_attempt: str, head_sha: str,
) -> dict:
    if (not repository or not run_id.isdigit() or int(run_id) <= 0
            or not run_attempt.isdigit() or int(run_attempt) <= 0
            or len(head_sha) != 40 or any(ch not in "0123456789abcdef" for ch in head_sha)):
        raise RunnerBillingGuardError("runner_guard_run_identity_invalid")
    billing = evaluate_actions_billing_guard(
        repository_private=repository_private,
        runner_label=runner_label,
        owner_confirmed=owner_confirmed,
    )
    if billing.get("dispatch") != "true":
        raise RunnerBillingGuardError("runner_guard_billing_blocked")
    return {
        "schema": "orca-runner-billing-guard-v1",
        "repository": repository, "run_id": run_id,
        "run_attempt": run_attempt, "head_sha": head_sha,
        "runner_label": runner_label, "repository_private": repository_private,
        "owner_budget_confirmed": owner_confirmed.strip().lower() == "true",
        "billing_guard_decision": billing["decision"],
        "provider_inference_cost_usd": "0",
        "role": "parent_orchestrator_no_model_inference",
    }


def main() -> int:
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    token = os.environ.get("GITHUB_TOKEN", "")
    evidence_path = Path(os.environ.get(
        "ORCA_RUNNER_BILLING_GUARD_PATH", "/tmp/orca-runner-billing-guard.json",
    ))
    try:
        evidence = build_runner_guard(
            repository=repository,
            repository_private=_repository_private(repository, token),
            runner_label=os.environ.get("RUNNER_LABEL", "ubuntu-24.04"),
            owner_confirmed=os.environ.get("FREE_ONLY_BILLING_GUARD_CONFIRMED", ""),
            run_id=os.environ.get("GITHUB_RUN_ID", ""),
            run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""),
            head_sha=os.environ.get("GITHUB_SHA", ""),
        )
    except Exception as exc:
        raise RunnerBillingGuardError("runner_guard_rejected:" + type(exc).__name__) from None
    evidence_path.write_text(json.dumps(evidence, sort_keys=True) + "\n", encoding="utf-8")
    env_path = os.environ.get("GITHUB_ENV")
    if env_path:
        with open(env_path, "a", encoding="utf-8") as env_file:
            env_file.write("ORCA_RUNNER_BILLING_GUARD_PATH=" + str(evidence_path) + "\n")
            env_file.write("ORCA_RUNNER_BILLING_GUARD_VERIFIED=true\n")
    print(json.dumps({"status": "PASS", "evidence_path": str(evidence_path)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

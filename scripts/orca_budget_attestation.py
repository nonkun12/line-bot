"""Create and validate a run-bound, local-model budget attestation for Orca.

The attestation covers provider inference spend only. GitHub Actions runner
eligibility is evaluated separately by the repository's billing guard.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from scripts.github_actions_billing_guard import evaluate_actions_billing_guard

SCHEMA = "orca-budget-attestation-v1"
APPROVED_MODEL_PROFILES = {
    ("ollama", "lfm3:1.7b-qad-q4_0"): {"port": 11434, "path": ""},
    ("litert-lm", "gemma4-e2b"): {"port": 9379, "path": "/v1"},
}
APPROVED_RUNNERS = {"ubuntu-24.04", "ubuntu-22.04", "ubuntu-latest", "ubuntu-slim"}


class BudgetAttestationError(ValueError):
    """The current run cannot prove the free local inference lane."""


def _valid_sha(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def _validate_loopback_endpoint(
    endpoint: object, *, expected_port: int, expected_path: str,
    invalid_code: str, unsafe_code: str,
) -> None:
    if not isinstance(endpoint, str):
        raise BudgetAttestationError(invalid_code)
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError:
        raise BudgetAttestationError(invalid_code) from None
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost"}
        or port != expected_port
        or parsed.path.rstrip("/") != expected_path.rstrip("/")
    ):
        raise BudgetAttestationError(invalid_code)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise BudgetAttestationError(unsafe_code)


def build_attestation(
    *,
    repository: str,
    repository_private: object,
    runner_label: str,
    owner_confirmed: str,
    run_id: str,
    run_attempt: str,
    base_sha: str,
    provider: str,
    model: str,
    endpoint: str,
    inference_verified: str,
) -> dict[str, object]:
    if not isinstance(repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise BudgetAttestationError("repository_identity_invalid")
    if not isinstance(run_id, str) or not run_id.isdigit() or not isinstance(run_attempt, str) or not run_attempt.isdigit():
        raise BudgetAttestationError("workflow_run_identity_invalid")
    if int(run_id) <= 0 or int(run_attempt) <= 0 or not _valid_sha(base_sha):
        raise BudgetAttestationError("workflow_commit_identity_invalid")
    if runner_label not in APPROVED_RUNNERS:
        raise BudgetAttestationError("runner_not_in_free_standard_allowlist")
    profile = APPROVED_MODEL_PROFILES.get((provider, model))
    if profile is None:
        raise BudgetAttestationError("model_provider_not_approved")
    _validate_loopback_endpoint(
        endpoint,
        expected_port=profile["port"],
        expected_path=profile["path"],
        invalid_code="model_endpoint_not_loopback",
        unsafe_code="model_endpoint_has_unsafe_components",
    )
    if inference_verified.strip().lower() != "true":
        raise BudgetAttestationError("local_inference_not_verified")

    billing = evaluate_actions_billing_guard(
        repository_private=repository_private,
        runner_label=runner_label,
        owner_confirmed=owner_confirmed,
    )
    if billing["dispatch"] != "true":
        raise BudgetAttestationError("actions_billing_guard_blocked")

    return {
        "schema": SCHEMA,
        "repository": repository,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "base_sha": base_sha,
        "runner_label": runner_label,
        "repository_private": repository_private,
        "owner_budget_confirmed": owner_confirmed.strip().lower() == "true",
        "billing_guard_decision": billing["decision"],
        "provider": provider,
        "model": model,
        "endpoint": endpoint,
        "local_inference_verified": True,
        "provider_cost_usd": "0",
        "cost_scope": "local_model_provider_inference_only",
    }


def validate_attestation(
    evidence: object,
    *,
    repository: str,
    run_id: str,
    run_attempt: str,
    base_sha: str,
) -> dict[str, object]:
    if not isinstance(evidence, dict):
        raise BudgetAttestationError("attestation_invalid")
    expected = {
        "schema": SCHEMA,
        "repository": repository,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "base_sha": base_sha,
        "provider": evidence.get("provider"),
        "model": evidence.get("model"),
        "local_inference_verified": True,
        "provider_cost_usd": "0",
        "cost_scope": "local_model_provider_inference_only",
    }
    if any(evidence.get(key) != value for key, value in expected.items()):
        raise BudgetAttestationError("attestation_identity_or_scope_mismatch")
    profile = APPROVED_MODEL_PROFILES.get((evidence.get("provider"), evidence.get("model")))
    if profile is None:
        raise BudgetAttestationError("attestation_model_provider_not_approved")
    runner_label = evidence.get("runner_label")
    repository_private = evidence.get("repository_private")
    owner_confirmed = evidence.get("owner_budget_confirmed")
    if runner_label not in APPROVED_RUNNERS or type(repository_private) is not bool or type(owner_confirmed) is not bool:
        raise BudgetAttestationError("attestation_billing_inputs_invalid")
    billing = evaluate_actions_billing_guard(
        repository_private=repository_private,
        runner_label=runner_label,
        owner_confirmed="true" if owner_confirmed else "false",
    )
    if billing["dispatch"] != "true" or evidence.get("billing_guard_decision") != billing["decision"]:
        raise BudgetAttestationError("attestation_billing_decision_invalid")
    _validate_loopback_endpoint(
        evidence.get("endpoint"),
        expected_port=profile["port"],
        expected_path=profile["path"],
        invalid_code="attestation_endpoint_invalid",
        unsafe_code="attestation_endpoint_has_unsafe_components",
    )
    return evidence


def _repository_private(repository: str, token: str) -> bool:
    if not repository or not token:
        raise BudgetAttestationError("github_repository_context_missing")
    request = urllib.request.Request(
        "https://api.github.com/repos/" + repository,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read(1_000_000).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError):
        raise BudgetAttestationError("github_repository_metadata_unavailable") from None
    private = payload.get("private") if isinstance(payload, dict) else None
    if type(private) is not bool:
        raise BudgetAttestationError("github_repository_visibility_unverifiable")
    return private


def main() -> int:
    evidence_path = Path(os.environ.get("ORCA_BUDGET_ATTESTATION_PATH", "/tmp/orca-budget-attestation.json"))
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    evidence = build_attestation(
        repository=repository,
        repository_private=_repository_private(repository, os.environ.get("GITHUB_TOKEN", "")),
        runner_label=os.environ.get("RUNNER_LABEL", "ubuntu-24.04"),
        owner_confirmed=os.environ.get("FREE_ONLY_BILLING_GUARD_CONFIRMED", ""),
        run_id=os.environ.get("GITHUB_RUN_ID", ""),
        run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""),
        base_sha=os.environ.get("GITHUB_SHA", ""),
        provider=os.environ.get("RSI_MODEL_PROVIDER", os.environ.get("LOCAL_MODEL_PROVIDER", "")),
        model=os.environ.get("RSI_LOCAL_TASK_MODEL_NAME", ""),
        endpoint=os.environ.get("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434"),
        inference_verified=os.environ.get("LOCAL_MODEL_INFERENCE_VERIFIED", ""),
    )
    evidence_path.write_text(json.dumps(evidence, sort_keys=True) + "\n", encoding="utf-8")
    env_path = os.environ.get("GITHUB_ENV")
    if env_path:
        with open(env_path, "a", encoding="utf-8") as env_file:
            env_file.write("ORCA_BUDGET_ATTESTATION_PATH=" + str(evidence_path) + "\n")
            env_file.write("ORCA_BUDGET_EVIDENCE_VERIFIED=true\n")
    print(json.dumps({"status": "PASS", "schema": SCHEMA, "evidence_path": str(evidence_path)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

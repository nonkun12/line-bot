import pytest

from scripts.orca_budget_attestation import (
    BudgetAttestationError,
    build_attestation,
    validate_attestation,
)

BASE = "a" * 40


def build(**overrides):
    values = {
        "repository": "nonkun12/line-bot",
        "repository_private": False,
        "runner_label": "ubuntu-24.04",
        "owner_confirmed": "false",
        "run_id": "48210000000",
        "run_attempt": "1",
        "base_sha": BASE,
        "provider": "litert-lm",
        "model": "gemma4-e2b",
        "endpoint": "http://127.0.0.1:9379/v1",
        "inference_verified": "true",
    }
    values.update(overrides)
    return build_attestation(**values)


def test_attestation_is_bound_to_run_sha_and_local_provider():
    evidence = build()
    assert evidence["schema"] == "orca-budget-attestation-v1"
    assert evidence["provider_cost_usd"] == "0"
    assert evidence["cost_scope"] == "local_model_provider_inference_only"
    assert validate_attestation(
        evidence,
        repository="nonkun12/line-bot",
        run_id="48210000000",
        run_attempt="1",
        base_sha=BASE,
    ) == evidence


@pytest.mark.parametrize("endpoint", [
    "https://api.example.com:9379",
    "http://0.0.0.0:9379",
    "http://127.0.0.1:9380",
])
def test_rejects_non_loopback_or_wrong_port(endpoint):
    with pytest.raises(BudgetAttestationError, match="model_endpoint_not_loopback"):
        build(endpoint=endpoint)


@pytest.mark.parametrize("endpoint", [
    "http://user@127.0.0.1:9379",
    "http://user:pass@127.0.0.1:9379",
    "http://127.0.0.1:9379/?token=x",
    "http://127.0.0.1:9379/#fragment",
    "http://127.0.0.1:bad",
    "http://[::1]:9379",
])
def test_rejects_unsafe_endpoint_components_during_build(endpoint):
    with pytest.raises(BudgetAttestationError):
        build(endpoint=endpoint)


@pytest.mark.parametrize("endpoint", [
    "http://user@127.0.0.1:9379",
    "http://user:pass@127.0.0.1:9379",
    "http://127.0.0.1:9379/?token=x",
    "http://127.0.0.1:9379/#fragment",
    "http://127.0.0.1:bad",
    "http://[::1]:9379",
])
def test_rejects_tampered_endpoint_components_during_validation(endpoint):
    evidence = build()
    evidence["endpoint"] = endpoint
    with pytest.raises(BudgetAttestationError):
        validate_attestation(
            evidence,
            repository="nonkun12/line-bot",
            run_id="48210000000",
            run_attempt="1",
            base_sha=BASE,
        )


def test_rejects_missing_real_inference():
    with pytest.raises(BudgetAttestationError, match="local_inference_not_verified"):
        build(inference_verified="false")


def test_rejects_literal_backslash_n_suffix():
    # A malformed GITHUB_ENV write leaves the two characters "\" and "n",
    # which .strip() cannot remove. The script must fail closed, not coerce it.
    with pytest.raises(BudgetAttestationError, match="local_inference_not_verified"):
        build(inference_verified="true\\n")


def test_accepts_real_whitespace_from_env_file_line():
    evidence = build(inference_verified="true\n")
    assert evidence["local_inference_verified"] is True


def test_rejects_nonstandard_runner():
    with pytest.raises(BudgetAttestationError, match="runner_not_in_free_standard_allowlist"):
        build(runner_label="ubuntu-24.04-8core")


def test_rejects_nonapproved_model_or_provider():
    with pytest.raises(BudgetAttestationError, match="model_provider_not_approved"):
        build(model="paid-provider-model")


def test_rejects_unverified_repository_billing_context():
    with pytest.raises(BudgetAttestationError, match="actions_billing_guard_blocked"):
        build(repository_private=None)


def test_rejects_replayed_or_substituted_run_identity():
    evidence = build()
    with pytest.raises(BudgetAttestationError, match="attestation_identity_or_scope_mismatch"):
        validate_attestation(
            evidence,
            repository="nonkun12/line-bot",
            run_id="48210000001",
            run_attempt="1",
            base_sha=BASE,
        )


def test_rejects_billing_decision_inconsistent_with_repository_visibility():
    evidence = build()
    evidence["repository_private"] = True
    with pytest.raises(BudgetAttestationError, match="attestation_billing_decision_invalid"):
        validate_attestation(
            evidence,
            repository="nonkun12/line-bot",
            run_id="48210000000",
            run_attempt="1",
            base_sha=BASE,
        )



def test_gemma4_litert_budget_attestation_matches_three_worker_runtime():
    evidence = build(
        provider="litert-lm",
        model="gemma4-e2b",
        endpoint="http://127.0.0.1:9379/v1",
    )
    assert evidence["provider"] == "litert-lm"
    assert evidence["model"] == "gemma4-e2b"
    assert evidence["endpoint"] == "http://127.0.0.1:9379/v1"
    assert validate_attestation(
        evidence,
        repository="nonkun12/line-bot",
        run_id="48210000000",
        run_attempt="1",
        base_sha=BASE,
    ) == evidence


@pytest.mark.parametrize("provider,model", [
    ("ollama", "gemma4-e2b"),
    ("litert-lm", "lfm3:1.7b-qad-q4_0"),
    ("paid-provider", "gemma4-e2b"),
])
def test_rejects_nonapproved_provider_or_model(provider, model):
    with pytest.raises(BudgetAttestationError, match="model_provider_not_approved"):
        build(provider=provider, model=model)


def test_rejects_litert_endpoint_with_wrong_port():
    with pytest.raises(BudgetAttestationError, match="model_endpoint_not_loopback"):
        build(endpoint="http://127.0.0.1:9380/v1")

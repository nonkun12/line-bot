from __future__ import annotations

import pytest

from scripts.orca_runner_billing_guard import (
    RunnerBillingGuardError, build_runner_guard,
)


def test_parent_runner_guard_does_not_require_local_model_inference():
    result = build_runner_guard(
        repository="nonkun12/line-bot", repository_private=False,
        runner_label="ubuntu-24.04", owner_confirmed="true",
        run_id="51300000000", run_attempt="1", head_sha="a" * 40,
    )
    assert result["schema"] == "orca-runner-billing-guard-v1"
    assert result["role"] == "parent_orchestrator_no_model_inference"
    assert result["provider_inference_cost_usd"] == "0"


def test_parent_runner_guard_rejects_private_repo_and_unconfirmed_budget():
    with pytest.raises(RunnerBillingGuardError, match="runner_guard_billing_blocked"):
        build_runner_guard(
            repository="nonkun12/line-bot", repository_private=True,
            runner_label="ubuntu-24.04", owner_confirmed="false",
            run_id="51300000000", run_attempt="1", head_sha="a" * 40,
        )
    public_free = build_runner_guard(
        repository="nonkun12/line-bot", repository_private=False,
        runner_label="ubuntu-24.04", owner_confirmed="false",
        run_id="51300000000", run_attempt="1", head_sha="a" * 40,
    )
    assert public_free["billing_guard_decision"] == "FREE_PUBLIC_REPOSITORY_STANDARD_RUNNER"


def test_parent_runner_guard_rejects_non_allowlisted_runner_and_bad_identity():
    with pytest.raises(RunnerBillingGuardError, match="runner_guard_billing_blocked"):
        build_runner_guard(
            repository="nonkun12/line-bot", repository_private=False,
            runner_label="self-hosted", owner_confirmed="true",
            run_id="51300000000", run_attempt="1", head_sha="a" * 40,
        )
    with pytest.raises(RunnerBillingGuardError, match="run_identity_invalid"):
        build_runner_guard(
            repository="nonkun12/line-bot", repository_private=False,
            runner_label="ubuntu-24.04", owner_confirmed="true",
            run_id="fake", run_attempt="1", head_sha="a" * 40,
        )

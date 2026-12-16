from scripts.github_actions_billing_guard import evaluate_actions_billing_guard


def test_public_repository_standard_runner_is_free_without_budget_variable():
    assert evaluate_actions_billing_guard(
        repository_private=False,
        runner_label="ubuntu-latest",
        owner_confirmed="",
    ) == {
        "dispatch": "true",
        "decision": "FREE_PUBLIC_REPOSITORY_STANDARD_RUNNER",
    }


def test_private_repository_requires_explicit_owner_budget_confirmation():
    result = evaluate_actions_billing_guard(
        repository_private=True,
        runner_label="ubuntu-latest",
        owner_confirmed="",
    )
    assert result == {
        "dispatch": "false",
        "decision": "SKIPPED_PRIVATE_REPOSITORY_BUDGET_UNCONFIRMED",
    }


def test_private_repository_passes_only_with_exact_true_confirmation():
    result = evaluate_actions_billing_guard(
        repository_private=True,
        runner_label="ubuntu-latest",
        owner_confirmed=" true ",
    )
    assert result == {
        "dispatch": "true",
        "decision": "PRIVATE_REPOSITORY_OWNER_BUDGET_CONFIRMED",
    }


def test_unknown_visibility_fails_closed():
    result = evaluate_actions_billing_guard(
        repository_private=None,
        runner_label="ubuntu-latest",
        owner_confirmed="true",
    )
    assert result["dispatch"] == "false"
    assert result["decision"] == "SKIPPED_REPOSITORY_VISIBILITY_UNKNOWN"


def test_nonstandard_runner_is_never_accepted_by_free_only_guard():
    result = evaluate_actions_billing_guard(
        repository_private=False,
        runner_label="ubuntu-latest-8-cores",
        owner_confirmed="true",
    )
    assert result["dispatch"] == "false"
    assert result["decision"] == "SKIPPED_NONSTANDARD_RUNNER"


def test_boolean_visibility_is_not_accepted_as_unknown_or_integer():
    # Exact bool is required: Python's bool/int relationship must not widen
    # the visibility contract to numeric or string values.
    result = evaluate_actions_billing_guard(
        repository_private=1,
        runner_label="ubuntu-latest",
        owner_confirmed="true",
    )
    assert result["dispatch"] == "false"

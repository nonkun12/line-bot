"""Fail-closed GitHub Actions billing guard for the Loop scheduler."""
from __future__ import annotations

# Standard GitHub-hosted runners only. Larger/custom runners can incur charges
# even for public repositories and must never pass the free-only gate.
STANDARD_GITHUB_HOSTED_RUNNERS = frozenset(
    {
        "ubuntu-latest",
        "ubuntu-24.04",
        "ubuntu-22.04",
        "ubuntu-26.04",
        "ubuntu-slim",
        "windows-latest",
        "windows-2025",
        "windows-2022",
        "macos-latest",
        "macos-15",
        "macos-26",
        "macos-15-intel",
        "macos-26-intel",
    }
)


def evaluate_actions_billing_guard(
    *,
    repository_private: object,
    runner_label: str,
    owner_confirmed: str,
) -> dict[str, str]:
    """Allow free public standard runners; require explicit guard for private repos."""
    if type(repository_private) is not bool:
        return {
            "dispatch": "false",
            "decision": "SKIPPED_REPOSITORY_VISIBILITY_UNKNOWN",
        }
    if not isinstance(runner_label, str) or runner_label not in STANDARD_GITHUB_HOSTED_RUNNERS:
        return {
            "dispatch": "false",
            "decision": "SKIPPED_NONSTANDARD_RUNNER",
        }
    if repository_private is False:
        return {
            "dispatch": "true",
            "decision": "FREE_PUBLIC_REPOSITORY_STANDARD_RUNNER",
        }
    if isinstance(owner_confirmed, str) and owner_confirmed.strip().lower() == "true":
        return {
            "dispatch": "true",
            "decision": "PRIVATE_REPOSITORY_OWNER_BUDGET_CONFIRMED",
        }
    return {
        "dispatch": "false",
        "decision": "SKIPPED_PRIVATE_REPOSITORY_BUDGET_UNCONFIRMED",
    }

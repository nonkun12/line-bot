"""Fail-closed guard requiring durable protection on Orca's state branch."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


class OrcaStateBranchGuardError(RuntimeError):
    """The durable state branch is not demonstrably protected."""


def _get_json(url: str, *, token: str) -> dict:
    request = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "line-bot-orca-state-guard",
    })
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read(1_000_000).decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("invalid_github_payload")
    return payload


def require_protected_branch(*, repository: str, branch: str, token: str) -> None:
    if (not isinstance(repository, str) or repository.count("/") != 1
            or not isinstance(branch, str) or not branch
            or not isinstance(token, str) or not token.strip()):
        raise OrcaStateBranchGuardError("orca_state_branch_guard_identity_invalid")

    encoded_branch = urllib.parse.quote(branch, safe="")
    base_url = "https://api.github.com/repos/" + repository + "/branches/" + encoded_branch
    try:
        branch_payload = _get_json(base_url, token=token)
        if branch_payload.get("protected") is not True:
            raise OrcaStateBranchGuardError("orca_state_branch_not_protected")

        protection = _get_json(base_url + "/protection", token=token)
    except OrcaStateBranchGuardError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, ValueError):
        raise OrcaStateBranchGuardError(
            "orca_state_branch_protection_unverifiable"
        ) from None

    reviews = protection.get("required_pull_request_reviews")
    force_pushes = protection.get("allow_force_pushes")
    deletions = protection.get("allow_deletions")
    if not isinstance(reviews, dict):
        raise OrcaStateBranchGuardError("orca_state_pull_request_reviews_required")
    if not isinstance(force_pushes, dict) or force_pushes.get("enabled") is not False:
        raise OrcaStateBranchGuardError("orca_state_force_push_must_be_disabled")
    if not isinstance(deletions, dict) or deletions.get("enabled") is not False:
        raise OrcaStateBranchGuardError("orca_state_deletion_must_be_disabled")

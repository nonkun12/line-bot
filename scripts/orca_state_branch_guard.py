"""Fail-closed guard requiring GitHub protection on Orca's durable state branch.

Use the branch metadata endpoint: its protected field covers branch
protection and active rulesets, and is readable with Contents: read. The
separate /protection endpoint requires Administration: read, which the
workflow GITHUB_TOKEN cannot grant.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request


class OrcaStateBranchGuardError(RuntimeError):
    """The durable state branch is not demonstrably protected."""


def require_protected_branch(*, repository: str, branch: str, token: str) -> None:
    if (not isinstance(repository, str) or repository.count("/") != 1
            or not isinstance(branch, str) or not branch
            or not isinstance(token, str) or not token.strip()):
        raise OrcaStateBranchGuardError("orca_state_branch_guard_identity_invalid")
    encoded_branch = urllib.parse.quote(branch, safe="")
    url = (
        "https://api.github.com/repos/" + repository
        + "/branches/" + encoded_branch
    )
    request = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "line-bot-orca-state-guard",
    })
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read(1_000_000).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, ValueError):
        raise OrcaStateBranchGuardError(
            "orca_state_branch_protection_unverifiable"
        ) from None
    if not isinstance(payload, dict) or payload.get("protected") is not True:
        raise OrcaStateBranchGuardError("orca_state_branch_not_protected")

from unittest.mock import Mock, patch

import pytest

from scripts.orca_state_branch_guard import (
    OrcaStateBranchGuardError,
    require_protected_branch,
)


def _response(payload):
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.read.return_value = __import__("json").dumps(payload).encode()
    return response


GOOD_PROTECTION = {
    "required_pull_request_reviews": {"required_approving_review_count": 1},
    "allow_force_pushes": {"enabled": False},
    "allow_deletions": {"enabled": False},
}


def _check(responses):
    with patch("scripts.orca_state_branch_guard.urllib.request.urlopen",
               side_effect=[_response(item) for item in responses]):
        require_protected_branch(
            repository="owner/repo", branch="orca-state", token="token"
        )


def test_accepts_fully_protected_branch():
    _check([{"protected": True}, GOOD_PROTECTION])


@pytest.mark.parametrize("payload", [
    {"protected": False},
    {},
    [],
])
def test_rejects_unprotected_or_invalid_branch_metadata(payload):
    with patch("scripts.orca_state_branch_guard.urllib.request.urlopen",
               return_value=_response(payload)):
        with pytest.raises(OrcaStateBranchGuardError,
                           match="orca_state_branch_not_protected"):
            require_protected_branch(
                repository="owner/repo", branch="orca-state", token="token"
            )


@pytest.mark.parametrize(("protection", "reason"), [
    ({"allow_force_pushes": {"enabled": False},
      "allow_deletions": {"enabled": False}},
     "orca_state_pull_request_reviews_required"),
    ({"required_pull_request_reviews": {},
      "allow_force_pushes": {"enabled": True},
      "allow_deletions": {"enabled": False}},
     "orca_state_force_push_must_be_disabled"),
    ({"required_pull_request_reviews": {},
      "allow_force_pushes": {"enabled": False},
      "allow_deletions": {"enabled": True}},
     "orca_state_deletion_must_be_disabled"),
])
def test_rejects_incomplete_protection_policy(protection, reason):
    with pytest.raises(OrcaStateBranchGuardError, match=reason):
        _check([{"protected": True}, protection])


def test_rejects_unverifiable_protection_metadata():
    with patch("scripts.orca_state_branch_guard.urllib.request.urlopen",
               side_effect=[_response({"protected": True}), OSError("network")]):
        with pytest.raises(OrcaStateBranchGuardError,
                           match="orca_state_branch_protection_unverifiable"):
            require_protected_branch(
                repository="owner/repo", branch="orca-state", token="token"
            )


def test_rejects_missing_identity():
    with pytest.raises(OrcaStateBranchGuardError,
                       match="orca_state_branch_guard_identity_invalid"):
        require_protected_branch(repository="owner/repo", branch="orca-state", token="")

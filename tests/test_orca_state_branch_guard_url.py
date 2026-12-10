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


def test_accepts_protected_branch():
    with patch("scripts.orca_state_branch_guard.urllib.request.urlopen",
               return_value=_response({"protected": True})):
        require_protected_branch(
            repository="owner/repo", branch="orca-state", token="token"
        )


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


def test_rejects_unverifiable_branch_metadata():
    with patch("scripts.orca_state_branch_guard.urllib.request.urlopen",
               side_effect=OSError("network")):
        with pytest.raises(OrcaStateBranchGuardError,
                           match="orca_state_branch_protection_unverifiable"):
            require_protected_branch(
                repository="owner/repo", branch="orca-state", token="token"
            )


def test_rejects_missing_identity():
    with pytest.raises(OrcaStateBranchGuardError,
                       match="orca_state_branch_guard_identity_invalid"):
        require_protected_branch(repository="owner/repo", branch="orca-state", token="")


def test_url_encodes_branch_path_segments_and_query_delimiters():
    response = _response({"protected": True})
    with patch("scripts.orca_state_branch_guard.urllib.request.urlopen",
               return_value=response) as open_url:
        require_protected_branch(
            repository="owner/repo", branch="feature/topic?draft#part", token="token"
        )
    requested = open_url.call_args.args[0]
    assert requested.full_url.endswith(
        "/branches/feature%2Ftopic%3Fdraft%23part"
    )

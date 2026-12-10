from unittest.mock import Mock, patch

from scripts.orca_state_branch_guard import require_protected_branch


def test_url_encodes_branch_path_segments_and_query_delimiters():
    response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.read.return_value = b'{"protected": true}'
    with patch(
        "scripts.orca_state_branch_guard.urllib.request.urlopen",
        return_value=response,
    ) as open_url:
        require_protected_branch(
            repository="owner/repo",
            branch="feature/topic?draft#part",
            token="token",
        )
    requested = open_url.call_args.args[0]
    assert requested.full_url.endswith(
        "/branches/feature%2Ftopic%3Fdraft%23part"
    )
    assert "/protection" not in requested.full_url

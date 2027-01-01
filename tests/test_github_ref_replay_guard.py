import io
import json
import urllib.error

import pytest

from scripts.github_ref_replay_guard import (
    GitHubRefReplayGuard,
    GitHubReplayGuardError,
)

REPO = "nonkun12/line-bot"
SHA = "a" * 40
NONCE = "b" * 32


class Response:
    def __init__(self, value):
        self.raw = json.dumps(value).encode()
    def __enter__(self):
        return self
    def __exit__(self, *_):
        return False
    def read(self, _limit):
        return self.raw


def http_error(code):
    return urllib.error.HTTPError(
        "https://api.github.com/test", code, "failure", {}, io.BytesIO(b"{}")
    )


def test_create_ref_atomically_consumes_nonce():
    seen = []
    def opener(request, timeout):
        seen.append((request.method, request.full_url, timeout))
        return Response({"ref": "refs/heads/orca-attestation-replay/" + NONCE,
                         "object": {"sha": SHA}})
    guard = GitHubRefReplayGuard(
        token="test-token", repository=REPO, anchor_sha=SHA, opener=opener,
    )
    assert guard(REPO, NONCE) is True
    assert seen[0][0] == "POST"
    assert "/git/refs" in seen[0][1]


def test_existing_ref_is_replay_not_fresh_nonce():
    calls = []
    def opener(request, timeout):
        calls.append(request.method)
        if request.method == "POST":
            raise http_error(422)
        return Response({"object": {"sha": SHA}})
    guard = GitHubRefReplayGuard(
        token="test-token", repository=REPO, anchor_sha=SHA, opener=opener,
    )
    assert guard(REPO, NONCE) is False
    assert calls == ["POST", "GET"]


def test_unconfirmed_ref_conflict_fails_closed():
    def opener(request, timeout):
        if request.method == "POST":
            raise http_error(422)
        raise http_error(404)
    guard = GitHubRefReplayGuard(
        token="test-token", repository=REPO, anchor_sha=SHA, opener=opener,
    )
    with pytest.raises(GitHubReplayGuardError, match="replay_guard_ref_conflict_unconfirmed"):
        guard(REPO, NONCE)


@pytest.mark.parametrize(("repository", "nonce", "reason"), [
    ("attacker/repo", NONCE, "replay_guard_repository_mismatch"),
    (REPO, "not-a-nonce", "replay_guard_nonce_invalid"),
])
def test_invalid_identity_is_rejected_before_api(repository, nonce, reason):
    def forbidden(*_args, **_kwargs):
        pytest.fail("API must not be called")
    guard = GitHubRefReplayGuard(
        token="test-token", repository=REPO, anchor_sha=SHA, opener=forbidden,
    )
    with pytest.raises(GitHubReplayGuardError, match=reason):
        guard(repository, nonce)


def test_created_ref_must_point_to_configured_anchor():
    guard = GitHubRefReplayGuard(
        token="test-token", repository=REPO, anchor_sha=SHA,
        opener=lambda *_args, **_kwargs: Response({"object": {"sha": "c" * 40}}),
    )
    with pytest.raises(GitHubReplayGuardError, match="replay_guard_created_ref_unverified"):
        guard(REPO, NONCE)

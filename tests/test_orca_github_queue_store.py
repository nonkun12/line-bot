import base64
import json
import urllib.error
from io import BytesIO

import pytest

from scripts.orca_github_queue_store import (
    GitHubQueueStateStore, QueueStateConflict, QueueStoreError,
)


BASE_SHA = "a" * 40
TREE_SHA = "b" * 40
STATE = {
    "schema_version": 1, "revision": 1, "global_hold": False,
    "emergency_stop": False, "emergency_stop_event": None,
    "tasks": [], "active_lease": None, "consumed_approval_ids": [],
}


class FakeResponse:
    def __init__(self, payload):
        self.raw = json.dumps(payload).encode("utf-8")
    def __enter__(self):
        return self
    def __exit__(self, *_args):
        return False
    def read(self, _limit):
        return self.raw


class FakeGitHub:
    def __init__(self, *, ref_sha=BASE_SHA):
        self.ref_sha = ref_sha
        self.calls = []
    def __call__(self, request, timeout=15):
        method = request.get_method()
        url = request.full_url
        self.calls.append((method, url))
        if method == "GET" and url.endswith("/git/ref/heads/orca-state"):
            return FakeResponse({"object": {"sha": self.ref_sha}})
        if method == "GET" and "/contents/state/queue.json?" in url:
            encoded = base64.b64encode(json.dumps(STATE).encode()).decode()
            return FakeResponse({"encoding": "base64", "content": encoded})
        if method == "GET" and url.endswith("/git/commits/" + BASE_SHA):
            return FakeResponse({"tree": {"sha": TREE_SHA}})
        if method == "POST" and url.endswith("/git/blobs"):
            return FakeResponse({"sha": "c" * 40})
        if method == "POST" and url.endswith("/git/trees"):
            return FakeResponse({"sha": "d" * 40})
        if method == "POST" and url.endswith("/git/commits"):
            return FakeResponse({"sha": "e" * 40})
        if method == "PATCH" and url.endswith("/git/refs/heads/orca-state"):
            return FakeResponse({"object": {"sha": "e" * 40}})
        raise AssertionError((method, url))


def test_load_reads_exact_ref_snapshot_and_validates_state():
    github = FakeGitHub()
    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=github,
    )
    ref, state = store.load()
    assert ref == BASE_SHA
    assert state == STATE
    assert len(github.calls) == 2


def test_commit_writes_git_objects_and_updates_ref_non_force():
    github = FakeGitHub()
    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=github,
    )
    changed = {**STATE, "revision": 2}
    result = store.commit(expected_ref_sha=BASE_SHA, new_state=changed)
    assert result == "e" * 40
    assert [method for method, _ in github.calls] == [
        "GET", "GET", "POST", "GET", "POST", "POST", "PATCH",
    ]


def test_stale_ref_is_rejected_before_any_write():
    github = FakeGitHub(ref_sha="f" * 40)
    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=github,
    )
    with pytest.raises(QueueStateConflict, match="queue_state_ref_changed"):
        store.commit(expected_ref_sha=BASE_SHA, new_state={**STATE, "revision": 2})
    assert all(method == "GET" for method, _ in github.calls)


def test_nonsequential_revision_is_rejected():
    github = FakeGitHub()
    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=github,
    )
    with pytest.raises(QueueStoreError, match="queue_state_revision_not_sequential"):
        store.commit(expected_ref_sha=BASE_SHA, new_state={**STATE, "revision": 3})


@pytest.mark.parametrize(
    ("route", "expected"),
    [
        ("/repos/owner/repo/git/ref/heads/orca-state",
         "queue_state_branch_ref_not_found"),
        ("/repos/owner/repo/contents/state/queue.json?ref=" + BASE_SHA,
         "queue_state_document_not_found"),
        ("/repos/owner/repo/unknown",
         "github_api_resource_not_found"),
    ],
)
def test_http_404_reports_resource_category(route, expected):
    def not_found(request, timeout=15):
        raise urllib.error.HTTPError(
            request.full_url, 404, "Not Found", {}, BytesIO(b"{}"),
        )

    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=not_found,
    )
    with pytest.raises(QueueStoreError, match=expected):
        store._request("GET", route)


@pytest.mark.parametrize(
    ("method", "route", "status", "expected"),
    [
        ("GET", "/repos/owner/repo/git/ref/heads/orca-state", 403,
         "github_api_http_status_403_get_git_ref_read_unclassified"),
        ("GET", "/repos/owner/repo/contents/state/queue.json", 401,
         "github_api_http_status_401_get_contents"),
        ("POST", "/repos/owner/repo/git/blobs", 403,
         "github_api_http_status_403_post_git_blob_create_unclassified"),
        ("PATCH", "/repos/owner/repo/git/refs/heads/orca-state", 403,
         "github_api_http_status_403_patch_git_ref_update_unclassified"),
    ],
)
def test_http_rejection_reports_only_safe_status_method_and_endpoint(
    method, route, status, expected,
):
    def rejected(request, timeout=15):
        raise urllib.error.HTTPError(
            request.full_url, status, "sensitive body must not leak", {},
            BytesIO(b"secret response content"),
        )

    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=rejected,
    )
    with pytest.raises(QueueStoreError, match=expected) as captured:
        store._request(method, route)
    assert "secret" not in str(captured.value)
    assert "sensitive" not in str(captured.value)

@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"message":"Resource not accessible by integration"}',
         "github_api_http_status_403_patch_git_ref_update_integration_permission"),
        (b'{"message":"Protected branch update failed"}',
         "github_api_http_status_403_patch_git_ref_update_branch_protection"),
        (b'{"message":"Ruleset rejected this update"}',
         "github_api_http_status_403_patch_git_ref_update_ruleset"),
        (b'{"message":"ref update failed"}',
         "github_api_http_status_403_patch_git_ref_update_ref_update_rejected"),
        (b'{"message":"permission denied"}',
         "github_api_http_status_403_patch_git_ref_update_write_permission"),
        (b'{"message":"secret provider detail"}',
         "github_api_http_status_403_patch_git_ref_update_unclassified"),
    ],
)
def test_http_403_is_reduced_to_allowlisted_category(body, expected):
    def rejected(request, timeout=15):
        raise urllib.error.HTTPError(
            request.full_url, 403, "forbidden", {}, BytesIO(body),
        )

    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=rejected,
    )
    with pytest.raises(QueueStoreError, match=expected) as captured:
        store._request("PATCH", "/repos/owner/repo/git/refs/heads/orca-state")
    assert "secret provider detail" not in str(captured.value)


def test_http_403_identity_like_provider_text_is_never_exposed():
    provider_text = b'{"message":"User alice@example.com lacks access; request id 12345"}'

    def rejected(request, timeout=15):
        raise urllib.error.HTTPError(
            request.full_url, 403, "forbidden", {}, BytesIO(provider_text),
        )

    store = GitHubQueueStateStore(
        token="test-token", repository="owner/repo", opener=rejected,
    )
    with pytest.raises(QueueStoreError) as captured:
        store._request("PATCH", "/repos/owner/repo/git/refs/heads/orca-state")

    diagnostic = str(captured.value)
    assert diagnostic.endswith("_unclassified")
    assert "alice@example.com" not in diagnostic
    assert "12345" not in diagnostic
    assert "lacks access" not in diagnostic

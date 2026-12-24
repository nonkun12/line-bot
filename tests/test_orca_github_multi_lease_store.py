import base64
import json

import pytest

from scripts.orca_multi_lease_queue import new_state
from scripts.orca_github_multi_lease_store import (
    GitHubMultiLeaseStateStore, MultiLeaseStateConflict, MultiLeaseStoreError,
)

REF = "a" * 40
DOCUMENT_SHA = "f" * 40
COMMIT = "e" * 40
COMPETING_COMMIT = "9" * 40
STATE = new_state()


class Response:
    def __init__(self, value):
        self.raw = json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, _):
        return self.raw


class FakeGitHub:
    def __init__(self, ref=REF):
        self.ref, self.calls, self.payloads = ref, [], []

    def __call__(self, request, timeout=15):
        method, url = request.get_method(), request.full_url
        payload = request.data
        self.calls.append((method, url))
        self.payloads.append(json.loads(payload) if payload else None)
        if method == "GET" and url.endswith("/git/ref/heads/orca-state"):
            return Response({"object": {"sha": self.ref}})
        if method == "GET" and "/contents/state/multi-lease-queue.json?" in url:
            raw = json.dumps(STATE).encode()
            return Response({
                "encoding": "base64",
                "content": base64.b64encode(raw).decode(),
                "sha": DOCUMENT_SHA,
            })
        if method == "PUT" and url.endswith("/contents/state/multi-lease-queue.json"):
            assert self.payloads[-1]["sha"] == DOCUMENT_SHA
            assert self.payloads[-1]["branch"] == "orca-state"
            self.ref = COMMIT
            return Response({"commit": {"sha": COMMIT}})
        raise AssertionError((method, url))


def make(github):
    return GitHubMultiLeaseStateStore(
        token="test", repository="owner/repo", opener=github
    )


def test_load_and_snapshot_validate_multi_lease_schema():
    gh = FakeGitHub()
    store = make(gh)
    ref, state = store.load()
    assert ref == REF and state == STATE
    assert store.snapshot() == STATE


def test_commit_uses_contents_blob_cas_and_sequential_revision():
    gh = FakeGitHub()
    store = make(gh)
    changed = {**STATE, "revision": 1}
    assert store.commit(expected_ref_sha=REF, new_state=changed) == COMMIT
    assert [method for method, _ in gh.calls] == ["GET", "GET", "PUT"]
    put = next(
        payload for (method, _), payload in zip(gh.calls, gh.payloads)
        if method == "PUT"
    )
    assert put["sha"] == DOCUMENT_SHA
    assert put["branch"] == "orca-state"
    assert json.loads(base64.b64decode(put["content"])) == changed

def test_concurrent_ref_advance_rejects_cas_without_overwriting_winner():
    import urllib.error

    github = FakeGitHub()

    def competing_writer_wins(request, timeout=15):
        if request.get_method() == "PUT":
            # Another writer changes the queue document before this update.
            github.calls.append((request.get_method(), request.full_url))
            github.payloads.append(json.loads(request.data))
            github.ref = COMPETING_COMMIT
            raise urllib.error.HTTPError(
                request.full_url, 409, "Conflict", {}, None
            )
        return github(request, timeout=timeout)

    with pytest.raises(MultiLeaseStateConflict, match="ref_conflict"):
        GitHubMultiLeaseStateStore(
            token="test", repository="owner/repo", opener=competing_writer_wins
        ).commit(expected_ref_sha=REF, new_state={**STATE, "revision": 1})

    assert github.ref == COMPETING_COMMIT
    assert [method for method, _ in github.calls][-1] == "PUT"


def test_stale_ref_fails_before_any_write():
    gh = FakeGitHub(ref="f" * 40)
    with pytest.raises(MultiLeaseStateConflict, match="ref_changed"):
        make(gh).commit(expected_ref_sha=REF, new_state={**STATE, "revision": 1})
    assert {method for method, _ in gh.calls} == {"GET"}


def test_invalid_schema_and_revision_fail_before_write():
    gh = FakeGitHub()
    with pytest.raises(MultiLeaseStoreError, match="state_invalid"):
        make(gh).commit(expected_ref_sha=REF, new_state={"revision": 1})
    assert gh.calls == []
    with pytest.raises(MultiLeaseStoreError, match="revision_not_sequential"):
        make(gh).commit(expected_ref_sha=REF, new_state={**STATE, "revision": 2})
    assert {method for method, _ in gh.calls} == {"GET"}


def test_http_failure_reports_safe_operation_and_status_without_response_body():
    import urllib.error

    def denied(request, timeout=15):
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    with pytest.raises(MultiLeaseStoreError, match="github_api_git_ref_read_http_403"):
        make(denied).load()


def test_http_403_preserves_bounded_github_permission_diagnostic():
    import io
    import urllib.error

    github = FakeGitHub()

    def denied(request, timeout=15):
        if request.get_method() == "PUT":
            body = json.dumps({
                "message": "Resource not accessible by integration",
                "documentation_url": "https://docs.github.com/rest",
                "errors": [{
                    "resource": "Reference",
                    "field": "sha",
                    "code": "protected",
                }],
            }).encode()
            raise urllib.error.HTTPError(
                request.full_url, 403, "Forbidden", {}, io.BytesIO(body)
            )
        return github(request, timeout=timeout)

    with pytest.raises(MultiLeaseStoreError) as caught:
        make(denied).commit(
            expected_ref_sha=REF, new_state={**STATE, "revision": 1}
        )
    message = str(caught.value)
    assert "github_api_contents_update_http_403" in message
    assert "Resource not accessible by integration" in message
    assert "protected" in message
    assert "https://docs.github.com/rest" in message

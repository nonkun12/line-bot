"""Regression tests for GitHub's distinct ref read and update endpoints."""
import pytest

from scripts import orca_github_multi_lease_store as multi_lease_module
from scripts import orca_github_queue_store as queue_module

REF = "a" * 40


@pytest.mark.parametrize(
    ("store_class", "module"),
    [
        (queue_module.GitHubQueueStateStore, queue_module),
        (multi_lease_module.GitHubMultiLeaseStateStore, multi_lease_module),
    ],
)
def test_read_ref_uses_singular_git_ref_endpoint(store_class, module, monkeypatch):
    store = store_class(token="test", repository="owner/repo")
    calls = []

    def request(method, route, payload=None):
        calls.append((method, route))
        return {"object": {"sha": REF}}

    monkeypatch.setattr(store, "_request", request)

    assert store._read_ref() == REF
    assert calls == [("GET", "/repos/owner/repo/git/ref/heads/orca-state")]


@pytest.mark.parametrize(
    ("store_class", "module"),
    [
        (queue_module.GitHubQueueStateStore, queue_module),
        (multi_lease_module.GitHubMultiLeaseStateStore, multi_lease_module),
    ],
)
def test_commit_uses_store_specific_write_endpoint(store_class, module, monkeypatch):
    store = store_class(token="test", repository="owner/repo")
    calls = []
    monkeypatch.setattr(module, "validate_state", lambda state: None)
    monkeypatch.setattr(store, "load", lambda: (REF, {"revision": 0}))

    is_multi_lease = store_class is multi_lease_module.GitHubMultiLeaseStateStore

    def request(method, route, payload=None):
        calls.append((method, route))
        if is_multi_lease:
            if method == "POST" and route.endswith("/git/blobs"):
                return {"sha": "b" * 40}
            if method == "GET" and route.endswith("/git/commits/" + REF):
                return {"tree": {"sha": "c" * 40}}
            if method == "POST" and route.endswith("/git/trees"):
                return {"sha": "d" * 40}
            if method == "POST" and route.endswith("/git/commits"):
                return {"sha": "e" * 40}
            if method == "PATCH" and route == "/repos/owner/repo/git/refs/heads/orca-state":
                return {"object": {"sha": "e" * 40}}
        else:
            if method == "POST" and route.endswith("/git/blobs"):
                return {"sha": "b" * 40}
            if method == "GET" and route.endswith("/git/commits/" + REF):
                return {"tree": {"sha": "c" * 40}}
            if method == "POST" and route.endswith("/git/trees"):
                return {"sha": "d" * 40}
            if method == "POST" and route.endswith("/git/commits"):
                return {"sha": "e" * 40}
            if method == "PATCH":
                return {"object": {"sha": "e" * 40}}
        raise AssertionError((method, route))

    monkeypatch.setattr(store, "_request", request)

    assert store.commit(expected_ref_sha=REF, new_state={"revision": 1}) == "e" * 40
    if is_multi_lease:
        writes = [(method, route) for method, route in calls if method == "PATCH"]
        assert writes == [
            ("PATCH", "/repos/owner/repo/git/refs/heads/orca-state")
        ]
    else:
        patches = [(method, route) for method, route in calls if method == "PATCH"]
        assert patches == [
            ("PATCH", "/repos/owner/repo/git/refs/heads/orca-state")
        ]

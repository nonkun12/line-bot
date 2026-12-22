import base64
import io
import json
import urllib.error

import pytest

from scripts.orca_github_recovery_replay_store import (
    GitHubRecoveryReplayStateStore, RecoveryCASConflict,
    RecoveryCASStoreError, validate_replay_state,
)

BLOB = "a" * 40
STATE = {
    "schema_version": 1, "revision": 0,
    "consumed_approval_ids": [], "consumed_nonces": [],
}


class Response:
    def __init__(self, value):
        self.raw = json.dumps(value).encode()
    def __enter__(self): return self
    def __exit__(self, *_): return False
    def read(self, _): return self.raw


class FakeGitHub:
    def __init__(self, state=None, blob=BLOB):
        self.state = state if state is not None else dict(STATE)
        self.blob = blob
        self.calls = []
    def __call__(self, request, timeout=15):
        method, url = request.get_method(), request.full_url
        self.calls.append(method)
        if method == "GET":
            raw = json.dumps(self.state).encode()
            return Response({
                "sha": self.blob, "encoding": "base64",
                "content": base64.b64encode(raw).decode(),
            })
        if method == "PUT":
            payload = json.loads(request.data)
            if "sha" in payload:
                assert payload["sha"] == self.blob
            self.state = json.loads(base64.b64decode(payload["content"]))
            self.blob = "b" * 40
            return Response({"commit": {"sha": "c" * 40}})
        raise AssertionError((method, url))


def make(github):
    return GitHubRecoveryReplayStateStore(
        token="test", repository="owner/repo", opener=github,
    )


def test_load_validates_and_returns_blob_cas_token():
    store = make(FakeGitHub())
    blob, state = store.load()
    assert blob == BLOB
    assert state == STATE


def test_initialize_creates_empty_ledger_once_and_reads_it_back():
    class MissingThenCreated(FakeGitHub):
        def __call__(self, request, timeout=15):
            if request.get_method() == "GET" and not self.calls:
                self.calls.append("GET")
                raise urllib.error.HTTPError(
                    request.full_url, 404, "Not Found", {}, io.BytesIO(b"{}")
                )
            return super().__call__(request, timeout=timeout)

    github = MissingThenCreated()
    blob, state = make(github).initialize()
    assert blob == "b" * 40
    assert state == STATE
    assert github.calls == ["GET", "PUT", "GET"]


def test_commit_persists_and_requires_readback_confirmation():
    github = FakeGitHub()
    updated = {
        "schema_version": 1, "revision": 1,
        "consumed_approval_ids": ["approval-1"],
        "consumed_nonces": ["nonce-1"],
    }
    commit = make(github).commit(expected_blob_sha=BLOB, new_state=updated)
    assert commit == "c" * 40
    assert github.state == updated
    assert github.calls == ["GET", "PUT", "GET"]


def test_stale_blob_fails_before_write():
    github = FakeGitHub(blob="d" * 40)
    updated = {**STATE, "revision": 1}
    with pytest.raises(RecoveryCASConflict, match="blob_changed"):
        make(github).commit(expected_blob_sha=BLOB, new_state=updated)
    assert "PUT" not in github.calls


def test_revision_must_advance_once_and_records_are_append_only():
    github = FakeGitHub()
    store = make(github)
    with pytest.raises(RecoveryCASStoreError, match="revision_not_sequential"):
        store.commit(expected_blob_sha=BLOB, new_state={**STATE, "revision": 2})

    prior = {
        "schema_version": 1, "revision": 4,
        "consumed_approval_ids": ["approval-old"],
        "consumed_nonces": ["nonce-old"],
    }
    github = FakeGitHub(state=prior)
    with pytest.raises(RecoveryCASStoreError, match="append_only"):
        make(github).commit(expected_blob_sha=BLOB, new_state={
            "schema_version": 1, "revision": 5,
            "consumed_approval_ids": [], "consumed_nonces": [],
        })


def test_replay_state_rejects_limit_overflow_and_duplicate_records():
    full = {
        "schema_version": 1, "revision": 100000,
        "consumed_approval_ids": [f"a-{i}" for i in range(100000)],
        "consumed_nonces": [f"n-{i}" for i in range(100000)],
    }
    assert validate_replay_state(full) is full
    overflow = {**full, "consumed_approval_ids": full["consumed_approval_ids"] + ["last"]}
    with pytest.raises(RecoveryCASStoreError, match="records_invalid"):
        validate_replay_state(overflow)
    duplicate = {**STATE, "consumed_approval_ids": ["same", "same"],
                 "consumed_nonces": ["n1", "n2"]}
    with pytest.raises(RecoveryCASStoreError, match="records_invalid"):
        validate_replay_state(duplicate)


def test_readback_mismatch_fails_closed():
    class MutatingReadback(FakeGitHub):
        def __call__(self, request, timeout=15):
            if request.get_method() == "GET" and len(self.calls) == 2:
                self.state = {**self.state, "revision": 9}
            return super().__call__(request, timeout=timeout)

    github = MutatingReadback()
    updated = {
        "schema_version": 1, "revision": 1,
        "consumed_approval_ids": ["approval-1"],
        "consumed_nonces": ["nonce-1"],
    }
    with pytest.raises(RecoveryCASStoreError, match="readback_mismatch"):
        make(github).commit(expected_blob_sha=BLOB, new_state=updated)



def test_commit_rejects_reordered_existing_replay_records():
    prior = {
        "schema_version": 1, "revision": 2,
        "consumed_approval_ids": ["approval-1", "approval-2"],
        "consumed_nonces": ["nonce-1", "nonce-2"],
    }
    github = FakeGitHub(state=prior)
    with pytest.raises(RecoveryCASStoreError, match="records_not_append_only"):
        make(github).commit(expected_blob_sha=BLOB, new_state={
            "schema_version": 1, "revision": 3,
            "consumed_approval_ids": ["approval-2", "approval-1", "approval-3"],
            "consumed_nonces": ["nonce-2", "nonce-1", "nonce-3"],
        })
    assert "PUT" not in github.calls


def test_commit_requires_exactly_one_approval_nonce_pair_per_revision():
    github = FakeGitHub()
    with pytest.raises(RecoveryCASStoreError, match="exactly_one_pair"):
        make(github).commit(expected_blob_sha=BLOB, new_state={
            "schema_version": 1, "revision": 1,
            "consumed_approval_ids": ["approval-1", "approval-2"],
            "consumed_nonces": ["nonce-1", "nonce-2"],
        })
    assert "PUT" not in github.calls

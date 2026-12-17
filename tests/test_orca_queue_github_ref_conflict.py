"""GitHub ref-update race handling for the durable Orca queue store."""
import base64
import json
import urllib.error

import pytest

from scripts.orca_github_queue_store import (
    GitHubQueueStateStore,
    QueueStateConflict,
)

BASE_SHA = "a" * 40
TREE_SHA = "b" * 40
STATE = {
    "schema_version": 1,
    "revision": 1,
    "global_hold": False,
    "emergency_stop": False,
    "emergency_stop_event": None,
    "tasks": [],
    "active_lease": None,
    "consumed_approval_ids": [],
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


class RefRaceGitHub:
    def __init__(self, status):
        self.status = status
        self.patch_payload = None

    def __call__(self, request, timeout=15):
        method = request.get_method()
        url = request.full_url
        if method == "GET" and url.endswith("/git/ref/heads/orca-state"):
            return FakeResponse({"object": {"sha": BASE_SHA}})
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
            self.patch_payload = json.loads(request.data.decode("utf-8"))
            raise urllib.error.HTTPError(
                url, self.status, "reference moved concurrently",
                hdrs=None, fp=None,
            )
        raise AssertionError((method, url))


@pytest.mark.parametrize("status", [409, 422])
def test_ref_update_race_is_reported_as_cas_conflict(status):
    github = RefRaceGitHub(status)
    store = GitHubQueueStateStore(
        token="test-token",
        repository="owner/repo",
        opener=github,
    )

    with pytest.raises(QueueStateConflict, match="queue_state_ref_conflict"):
        store.commit(
            expected_ref_sha=BASE_SHA,
            new_state={**STATE, "revision": 2},
        )

    assert github.patch_payload == {
        "sha": "e" * 40,
        "force": False,
    }

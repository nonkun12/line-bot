"""GitHub ref-update race handling for the durable Orca queue store."""
import json
import urllib.error

import pytest

from scripts.orca_github_queue_store import (
    GitHubQueueStateStore,
    QueueStateConflict,
)

from tests.test_orca_github_queue_store import (
    BASE_SHA,
    FakeGitHub,
    STATE,
)


class RefRaceGitHub(FakeGitHub):
    def __init__(self, status):
        super().__init__()
        self.status = status
        self.patch_payload = None

    def __call__(self, request, timeout=15):
        if request.get_method() == "PATCH":
            self.patch_payload = json.loads(request.data.decode("utf-8"))
            raise urllib.error.HTTPError(
                request.full_url,
                self.status,
                "reference moved concurrently",
                hdrs=None,
                fp=None,
            )
        return super().__call__(request, timeout=timeout)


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

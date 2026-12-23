from __future__ import annotations

import pytest

from scripts.orca_dispatch_independent_workers import (
    ChildDispatchError, _candidate_runs, dispatch_and_wait,
)


def test_candidate_matching_requires_exact_nonce_and_slot_title():
    rows = [
        {"id": 10, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=1"},
        {"id": 11, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=2"},
        {"id": 12, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=3"},
        {"id": 13, "display_title": "Orca independent worker [" + "b" * 32 + "] slot=1"},
        {"id": 14, "display_title": "Orca independent worker [" + "a" * 32 + "] slot=4"},
    ]
    result = _candidate_runs(rows, "a" * 32)
    assert [result[slot][0]["id"] for slot in ("1", "2", "3")] == [10, 11, 12]


def test_candidate_matching_rejects_non_list_input_as_empty():
    assert _candidate_runs({}, "a" * 32) == {"1": [], "2": [], "3": []}


def test_dispatch_requires_explicit_parent_authorization_and_main_identity():
    with pytest.raises(ChildDispatchError, match="identity_or_approval_invalid"):
        dispatch_and_wait(env={
            "GITHUB_REPOSITORY": "nonkun12/line-bot",
            "GITHUB_TOKEN": "token",
            "GITHUB_RUN_ID": "100",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_SHA": "a" * 40,
            "GITHUB_REF": "refs/heads/main",
            "CONFIRM_THREE_WORKER_EXECUTION": "false",
        }, opener=lambda *_args, **_kwargs: pytest.fail("API must not be called"))


@pytest.mark.parametrize("field,value", [
    ("GITHUB_REPOSITORY", "fork/line-bot"),
    ("GITHUB_RUN_ID", "100:1"),
    ("GITHUB_RUN_ATTEMPT", "0"),
    ("GITHUB_SHA", "short"),
    ("GITHUB_REF", "refs/heads/feature"),
])
def test_dispatch_rejects_invalid_parent_identity(field, value):
    env = {
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "GITHUB_TOKEN": "token",
        "GITHUB_RUN_ID": "100",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_REF": "refs/heads/main",
        "CONFIRM_THREE_WORKER_EXECUTION": "true",
    }
    env[field] = value
    with pytest.raises(ChildDispatchError, match="identity_or_approval_invalid"):
        dispatch_and_wait(env=env, opener=lambda *_args, **_kwargs: pytest.fail("API must not be called"))

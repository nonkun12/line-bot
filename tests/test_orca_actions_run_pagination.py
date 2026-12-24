from __future__ import annotations

import json

import pytest

from scripts.orca_actions_run_pagination import (
    ActionsRunPaginationError, fetch_workflow_runs,
)


class Response:
    def __init__(self, rows, link=""):
        self.body = json.dumps({"workflow_runs": rows}).encode()
        self.headers = {"Link": link}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit):
        return self.body[:limit]


def test_fetches_all_pages_and_finds_runs_beyond_first_100():
    page_one = [{"id": index} for index in range(100)]
    page_two = [{"id": 101, "display_title": "slot-1"},
                {"id": 102, "display_title": "slot-2"},
                {"id": 103, "display_title": "slot-3"}]
    responses = iter([
        Response(page_one, '<https://api.github.com/repos/nonkun12/line-bot/actions/runs?branch=main&event=workflow_dispatch&per_page=100&page=2>; rel="next"'),
        Response(page_two),
    ])
    requests = []

    def opener(request, timeout):
        requests.append((request.full_url, request.get_header("Authorization"), timeout))
        return next(responses)

    rows = fetch_workflow_runs(
        repository="nonkun12/line-bot", token="secret", opener=opener,
    )
    assert len(rows) == 103
    assert [row["id"] for row in rows[-3:]] == [101, 102, 103]
    assert len(requests) == 2
    assert all(item[1] == "Bearer secret" for item in requests)


def test_rejects_cross_origin_next_link_without_leaking_token():
    response = Response(
        [], '<https://attacker.example/collect?page=2>; rel="next"',
    )
    with pytest.raises(ActionsRunPaginationError, match="link_rejected"):
        fetch_workflow_runs(
            repository="nonkun12/line-bot", token="secret",
            opener=lambda *_args, **_kwargs: response,
        )


def test_rejects_ambiguous_next_links():
    response = Response(
        [], '<https://api.github.com/repos/nonkun12/line-bot/actions/runs?branch=main&event=workflow_dispatch&per_page=100&page=2>; rel="next", '
            '<https://api.github.com/repos/nonkun12/line-bot/actions/runs?branch=main&event=workflow_dispatch&per_page=100&page=3>; rel="next"',
    )
    with pytest.raises(ActionsRunPaginationError, match="next_ambiguous"):
        fetch_workflow_runs(
            repository="nonkun12/line-bot", token="secret",
            opener=lambda *_args, **_kwargs: response,
        )


def test_fails_closed_when_page_limit_is_reached():
    response = Response(
        [], '<https://api.github.com/repos/nonkun12/line-bot/actions/runs?branch=main&event=workflow_dispatch&per_page=100&page=2>; rel="next"',
    )
    with pytest.raises(ActionsRunPaginationError, match="page_limit_exceeded"):
        fetch_workflow_runs(
            repository="nonkun12/line-bot", token="secret", max_pages=1,
            opener=lambda *_args, **_kwargs: response,
        )


def test_rejects_invalid_page_shape():
    class BadResponse(Response):
        def __init__(self):
            self.body = b'{"workflow_runs":"not-an-array"}'
            self.headers = {"Link": ""}

    with pytest.raises(ActionsRunPaginationError, match="page_shape_invalid"):
        fetch_workflow_runs(
            repository="nonkun12/line-bot", token="secret",
            opener=lambda *_args, **_kwargs: BadResponse(),
        )


def test_rejects_skipped_page_even_when_next_link_is_same_origin_and_well_formed():
    response = Response(
        [], '<https://api.github.com/repos/nonkun12/line-bot/actions/runs?branch=main&event=workflow_dispatch&per_page=100&page=3>; rel="next"',
    )
    with pytest.raises(ActionsRunPaginationError, match="link_rejected"):
        fetch_workflow_runs(
            repository="nonkun12/line-bot", token="secret",
            opener=lambda *_args, **_kwargs: response,
        )

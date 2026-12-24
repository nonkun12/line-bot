"""Bounded, same-origin pagination for GitHub Actions workflow-run listings."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable


class ActionsRunPaginationError(RuntimeError):
    """A workflow-run listing could not be fetched completely and safely."""


def fetch_workflow_runs(
    *, repository: str, token: str, opener: Callable = urllib.request.urlopen,
    max_pages: int = 20, max_page_bytes: int = 2_000_000,
) -> list[dict]:
    """Fetch every page advertised by GitHub's Link header, failing closed on ambiguity."""
    if (not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
            or not isinstance(token, str) or not token
            or type(max_pages) is not int or max_pages < 1):
        raise ActionsRunPaginationError("workflow_run_pagination_input_invalid")
    base = f"https://api.github.com/repos/{repository}/actions/runs"
    next_url = base + "?branch=main&event=workflow_dispatch&per_page=100"
    expected = urllib.parse.urlsplit(base)
    visited: set[str] = set()
    rows: list[dict] = []
    current_page = 1
    for _ in range(max_pages):
        if next_url in visited:
            raise ActionsRunPaginationError("workflow_run_pagination_loop")
        parsed = urllib.parse.urlsplit(next_url)
        if (parsed.scheme != "https" or parsed.netloc != expected.netloc
                or parsed.path != expected.path or parsed.username or parsed.password
                or parsed.fragment):
            raise ActionsRunPaginationError("workflow_run_pagination_link_rejected")
        visited.add(next_url)
        request = urllib.request.Request(
            next_url,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with opener(request, timeout=15) as response:
                raw = response.read(max_page_bytes + 1)
                if len(raw) > max_page_bytes:
                    raise ActionsRunPaginationError("workflow_run_page_size_exceeded")
                payload = json.loads(raw.decode("utf-8"))
                link_header = response.headers.get("Link", "")
        except ActionsRunPaginationError:
            raise
        except (OSError, urllib.error.URLError, UnicodeError, json.JSONDecodeError):
            raise ActionsRunPaginationError("workflow_run_pagination_api_unavailable") from None
        page_rows = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(page_rows, list) or any(not isinstance(row, dict) for row in page_rows):
            raise ActionsRunPaginationError("workflow_run_page_shape_invalid")
        rows.extend(page_rows)
        next_links = re.findall(r'<([^>]+)>\s*;\s*rel="next"', link_header)
        if len(next_links) > 1:
            raise ActionsRunPaginationError("workflow_run_pagination_next_ambiguous")
        if not next_links:
            return rows
        candidate = urllib.parse.urljoin(next_url, next_links[0])
        candidate_parts = urllib.parse.urlsplit(candidate)
        query = urllib.parse.parse_qs(candidate_parts.query, keep_blank_values=True)
        if (candidate_parts.scheme != "https" or candidate_parts.netloc != expected.netloc
                or candidate_parts.path != expected.path or candidate_parts.fragment
                or candidate_parts.username or candidate_parts.password
                or query.get("branch") != ["main"]
                or query.get("event") != ["workflow_dispatch"]
                or query.get("per_page") != ["100"]
                or len(query.get("page", [])) != 1
                or not query["page"][0].isdigit()
                or int(query["page"][0]) != current_page + 1):
            raise ActionsRunPaginationError("workflow_run_pagination_link_rejected")
        current_page += 1
        next_url = candidate
    raise ActionsRunPaginationError("workflow_run_pagination_page_limit_exceeded")

"""Validate quarantine metadata at pytest collection time; never suppress failures."""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

import pytest

ISSUE = re.compile(r"(?:#([1-9][0-9]*)|https://github\.com/nonkun12/line-bot/issues/([1-9][0-9]*))\Z")
REQUIRED = {"reason", "issue", "expires"}


def pytest_collection_modifyitems(session: Any, config: Any, items: list[Any]) -> None:
    today = date.today()
    latest_expiry = today + timedelta(days=30)
    errors: list[str] = []
    for item in items:
        marks = list(item.iter_markers(name="quarantine"))
        if not marks:
            continue
        own_marks = [mark for mark in getattr(item, "own_markers", ()) if mark.name == "quarantine"]
        if len(marks) != 1 or len(own_marks) != 1:
            errors.append(f"{item.nodeid}: quarantine must be declared once on the individual test function")
            continue
        mark = marks[0]
        if not getattr(item, "originalname", item.name).startswith("test_"):
            errors.append(f"{item.nodeid}: quarantine is allowed only on test functions")
        if set(mark.kwargs) != REQUIRED or mark.args:
            errors.append(f"{item.nodeid}: quarantine requires exactly reason, issue, and expires keyword arguments")
            continue
        reason, issue, expires = (mark.kwargs[key] for key in ("reason", "issue", "expires"))
        if not isinstance(reason, str) or not reason.strip():
            errors.append(f"{item.nodeid}: quarantine reason must be non-empty")
        if not isinstance(issue, str) or not ISSUE.fullmatch(issue):
            errors.append(f"{item.nodeid}: quarantine issue must be #N or this repository's issue URL")
        if not isinstance(expires, str):
            errors.append(f"{item.nodeid}: quarantine expires must be an ISO date")
            continue
        try:
            expiry = date.fromisoformat(expires)
        except ValueError:
            errors.append(f"{item.nodeid}: quarantine expires must be an ISO date")
            continue
        if expiry <= today:
            errors.append(f"{item.nodeid}: quarantine marker is expired")
        elif expiry < today + timedelta(days=14):
            errors.append(f"{item.nodeid}: quarantine expiry must be at least 14 days ahead")
        elif expiry > latest_expiry:
            errors.append(f"{item.nodeid}: quarantine expiry may be at most 30 days ahead")
    if errors:
        raise pytest.UsageError("Invalid quarantine policy:\n- " + "\n- ".join(errors))

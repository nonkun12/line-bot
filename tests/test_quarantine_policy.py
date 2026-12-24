from __future__ import annotations

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from scripts.quarantine_policy import pytest_collection_modifyitems


def _item(**kwargs):
    mark = SimpleNamespace(name="quarantine", kwargs=kwargs, args=())
    return SimpleNamespace(
        nodeid="tests/test_flaky.py::test_network",
        name="test_network",
        originalname="test_network",
        iter_markers=lambda name: [mark],
        own_markers=[mark],
    )


def test_valid_quarantine_metadata_is_accepted():
    item = _item(
        reason="External service is nondeterministic",
        issue="#123",
        expires=(date.today() + timedelta(days=14)).isoformat(),
    )
    pytest_collection_modifyitems(None, None, [item])


def test_expired_quarantine_metadata_is_rejected():
    item = _item(reason="Known flake", issue="#123", expires="2026-01-31")
    with pytest.raises(pytest.UsageError, match="expired"):
        pytest_collection_modifyitems(None, None, [item])


def test_quarantine_requires_issue_reference():
    item = _item(reason="Known flake", issue="missing", expires=(date.today() + timedelta(days=10)).isoformat())
    with pytest.raises(pytest.UsageError, match="issue must"):
        pytest_collection_modifyitems(None, None, [item])


def test_quarantine_ttl_is_limited_to_30_days():
    item = _item(reason="Known flake", issue="#123", expires=(date.today() + timedelta(days=31)).isoformat())
    with pytest.raises(pytest.UsageError, match="at most 30 days"):
        pytest_collection_modifyitems(None, None, [item])

def test_quarantine_ttl_must_be_at_least_14_days():
    item = _item(reason="Known flake", issue="#123", expires=(date.today() + timedelta(days=13)).isoformat())
    with pytest.raises(pytest.UsageError, match="at least 14 days"):
        pytest_collection_modifyitems(None, None, [item])

def test_inherited_class_level_quarantine_is_rejected():
    item = _item(
        reason="Known flake",
        issue="#123",
        expires=(date.today() + timedelta(days=14)).isoformat(),
    )
    item.own_markers = []
    with pytest.raises(pytest.UsageError, match="individual test function"):
        pytest_collection_modifyitems(None, None, [item])

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from scripts.check_quarantine_ttl import scan_file


def _scan(tmp_path: Path, source: str):
    path = tmp_path / "test_quarantine_fixture.py"
    path.write_text(source, encoding="utf-8")
    return scan_file(path, date(2026, 12, 24), 30, 5)


def test_multiline_literal_metadata_passes(tmp_path):
    findings = _scan(tmp_path, '''
import pytest

@pytest.mark.quarantine(
    reason="flaky external clock",
    issue="#418",
    expires="2027-01-10",
)
def test_clock():
    pass
''')
    assert findings == []


def test_missing_metadata_and_dynamic_values_fail(tmp_path):
    findings = _scan(tmp_path, '''
import pytest
EXPIRES = "2027-01-10"

@pytest.mark.quarantine(reason="flaky", issue="#418", expires=EXPIRES)
def test_clock():
    pass
''')
    assert any(item.kind == "INVALID_DATE" for item in findings)


def test_expired_and_overlong_ttl_fail(tmp_path):
    findings = _scan(tmp_path, '''
import pytest

@pytest.mark.quarantine(reason="old", issue="#1", expires="2026-12-23")
def test_old():
    pass

@pytest.mark.quarantine(reason="too long", issue="ABC-2", expires="2027-02-01")
def test_long():
    pass
''')
    assert {item.kind for item in findings} == {"EXPIRED", "TTL_TOO_LONG"}


def test_module_pytestmark_and_bad_issue_are_detected(tmp_path):
    findings = _scan(tmp_path, '''
import pytest
pytestmark = pytest.mark.quarantine(
    reason="flake", issue="https://example.com/ticket/9", expires="2027-01-10"
)
''')
    assert any(item.kind == "INVALID_ISSUE" for item in findings)


def test_comment_and_string_do_not_create_false_positive(tmp_path):
    findings = _scan(tmp_path, '''
# @pytest.mark.quarantine(reason="bad")
def test_docs():
    text = "@pytest.mark.quarantine(reason='bad')"
    assert text
''')
    assert findings == []

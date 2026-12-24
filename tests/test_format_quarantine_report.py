from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.format_quarantine_report import (
    build_markdown,
    build_webhook_payload,
    load_report,
    post_webhook,
)


def _report():
    return {
        "schema_version": 1,
        "as_of": "2026-12-24",
        "scanned_files": 12,
        "fail_count": 1,
        "warn_count": 1,
        "findings": [
            {"file": "tests/test_old.py", "line": 8, "node": "test_old",
             "kind": "EXPIRED", "severity": "FAIL", "message": "expired \\| fix"},
            {"file": "tests/test_soon.py", "line": 9, "node": "test_soon",
             "kind": "EXPIRING_SOON", "severity": "WARN", "message": "expires soon"},
        ],
    }


def test_markdown_separates_fail_and_warn_and_escapes_table_cells():
    output = build_markdown(_report(), repo="owner/repo")
    assert "FAIL (Expired / Invalid): `1`" in output
    assert "WARN (Expiring soon): `1`" in output
    assert "EXPIRED" in output and "EXPIRING_SOON" in output
    assert r"expired \| fix" in output


def test_payload_contains_text_blocks_and_run_link():
    payload = build_webhook_payload(_report(), repo="owner/repo", run_url="https://github.com/run/1")
    assert payload["text"].startswith("[owner/repo]")
    assert any(block["type"] == "header" for block in payload["blocks"])
    assert any("Workflow Run" in element.get("text", "")
               for block in payload["blocks"] for element in block.get("elements", []))


def test_empty_report_is_valid_and_quiet():
    report = {**_report(), "findings": [], "fail_count": 0, "warn_count": 0}
    payload = build_webhook_payload(report)
    assert "FAIL=0, WARN=0" in payload["text"]


def test_load_report_rejects_invalid_shape(tmp_path: Path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"findings": "not-a-list"}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_report(path)


def test_webhook_requires_https():
    with pytest.raises(ValueError, match="HTTPS"):
        post_webhook("http://example.test/hook", {"text": "test", "blocks": []})

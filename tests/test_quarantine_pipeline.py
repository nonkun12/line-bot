from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_quarantine_ttl as ttl
import format_quarantine_report as fmt
import sync_quarantine_issues as sync


def test_ttl_ast_expired_warn_invalid_and_long_ttl(tmp_path: Path) -> None:
    source = tmp_path / "test_sample.py"
    source.write_text(
        '''
import pytest
@pytest.mark.quarantine(reason="soon", issue="#102", expires="2026-12-28")
def test_warn(): pass
@pytest.mark.quarantine(reason="old", issue="#101", expires="2026-12-20")
def test_expired(): pass
@pytest.mark.quarantine(reason="bad", issue="not-an-issue", expires="2026/12/31")
def test_invalid(): pass
@pytest.mark.quarantine(reason="long", issue="#103", expires="2027-06-01")
def test_long(): pass
''',
        encoding="utf-8",
    )
    findings = ttl.scan_file(source, date(2026, 12, 24), 30, 5)
    by_node = {}
    for finding in findings:
        by_node.setdefault(finding.node, set()).add((finding.kind, finding.severity))
    assert ("EXPIRING_SOON", "WARN") in by_node["test_warn"]
    assert ("EXPIRED", "FAIL") in by_node["test_expired"]
    assert ("INVALID_ISSUE", "FAIL") in by_node["test_invalid"]
    assert ("INVALID_DATE", "FAIL") in by_node["test_invalid"]
    assert ("TTL_TOO_LONG", "FAIL") in by_node["test_long"]


def test_ttl_module_pytestmark_and_bare_marker(tmp_path: Path) -> None:
    source = tmp_path / "test_module.py"
    source.write_text(
        '''
import pytest
pytestmark = [pytest.mark.quarantine(reason="bad", issue="invalid", expires="2026/12/31")]
@pytest.mark.quarantine
def test_bare(): pass
''',
        encoding="utf-8",
    )
    findings = ttl.scan_file(source, date(2026, 12, 24), 30, 5)
    assert any(f.kind == "INVALID_ISSUE" for f in findings)
    assert any(f.kind == "INVALID_DATE" for f in findings)
    assert any(f.node == "test_bare" and f.kind == "MISSING_META" for f in findings)


def test_ttl_cli_strict_writes_report_and_exits_one(tmp_path: Path, monkeypatch) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_expired.py").write_text(
        'import pytest\n@pytest.mark.quarantine(reason="old", issue="#1", expires="2026-01-01")\ndef test_old(): pass\n',
        encoding="utf-8",
    )
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", [
        "check_quarantine_ttl.py", "--tests-dir", str(tests_dir),
        "--as-of", "2026-12-24", "--out", str(output), "--strict",
    ])
    assert ttl.main() == 1
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["fail_count"] == 1


def test_format_markdown_escapes_pipe_and_payload_summarizes() -> None:
    report = {
        "as_of": "2026-12-24", "scanned_files": 2,
        "findings": [
            {"file": "tests/test_a.py", "line": 12, "node": "test_old",
             "kind": "EXPIRED", "severity": "FAIL", "message": "expired | check"},
            {"file": "tests/test_b.py", "line": 20, "node": "test_soon",
             "kind": "EXPIRING_SOON", "severity": "WARN", "message": "soon"},
        ],
    }
    markdown = fmt.build_markdown(report, repo="org/repo")
    assert "## Quarantine TTL Report" in markdown
    assert r"expired \| check" in markdown
    payload = fmt.build_webhook_payload(report, repo="org/repo")
    assert "FAIL=1, WARN=1" in payload["text"]
    assert len(payload["blocks"]) >= 4


def test_format_cli_skips_empty_webhook(tmp_path: Path, monkeypatch) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"as_of": "2026-12-24", "scanned_files": 1,
                                  "findings": []}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(fmt, "post_webhook", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(sys, "argv", [
        "format_quarantine_report.py", "--report", str(report),
        "--md-out", str(tmp_path / "summary.md"),
        "--payload-out", str(tmp_path / "payload.json"),
        "--webhook-url", "https://hooks.slack.invalid/test",
    ])
    assert fmt.main() == 0
    assert calls == []


def _finding(**overrides: Any) -> dict[str, Any]:
    value = {"file": "tests/test_x.py", "line": 10, "node": "test_x",
             "kind": "EXPIRED", "severity": "FAIL", "message": "expired"}
    value.update(overrides)
    return value


def test_fingerprint_ignores_line_and_message() -> None:
    assert sync.make_fingerprint(_finding(line=10)) == sync.make_fingerprint(
        _finding(line=99, message="different")
    )


def test_plan_deduplicates_and_plans_create_comment_and_resolve_comment() -> None:
    existing_finding = _finding()
    resolved = _finding(file="tests/test_gone.py", node="test_gone")
    existing = {
        sync.make_fingerprint(existing_finding): {"number": 42, "title": "existing"},
        sync.make_fingerprint(resolved): {"number": 77, "title": "resolved"},
    }
    report = {"as_of": "2026-12-24", "findings": [
        existing_finding, _finding(line=11, message="duplicate"),
        _finding(file="tests/test_new.py", node="test_new"),
    ]}
    actions = sync.plan_actions(report, existing, close_resolved=True)
    by_action = {action.action: action for action in actions}
    assert len(actions) == 3
    assert by_action["COMMENT"].issue_number == 42
    assert by_action["CREATE"].fingerprint == sync.make_fingerprint(
        _finding(file="tests/test_new.py", node="test_new")
    )
    assert by_action["CLOSE_CANDIDATE"].issue_number == 77
    assert "自動クローズは行いません" in by_action["CLOSE_CANDIDATE"].body


def test_dry_run_without_credentials_never_calls_github_api(tmp_path: Path, monkeypatch) -> None:
    report = tmp_path / "report.json"
    plan_path = tmp_path / "plan.json"
    report.write_text(json.dumps({"as_of": "2026-12-24", "findings": [_finding()]}),
                      encoding="utf-8")
    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected GitHub API call")
    monkeypatch.setattr(sync, "list_open_quarantine_issues", forbidden)
    monkeypatch.setattr(sync, "apply_actions", forbidden)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(sys, "argv", [
        "sync_quarantine_issues.py", "--report", str(report),
        "--plan-out", str(plan_path),
    ])
    assert sync.main() == 0
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert plan["mode"] == "dry-run"
    assert plan["automatic_close"] is False
    assert plan["actions"][0]["action"] == "CREATE"


def test_apply_actions_uses_api_for_create_comment_only(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(sync, "_api_request",
                        lambda method, url, token, payload=None, timeout_sec=15:
                        calls.append((method, url, payload)))
    monkeypatch.setattr(sync, "_has_comment_marker", lambda *args, **kwargs: False)
    create = sync.IssueAction("CREATE", "a" * 64, "title", "body")
    marker = "<!-- quarantine-sync: fp=" + "b" * 64 + " as_of=2026-12-24 kind=resolved -->"
    comment = sync.IssueAction("CLOSE_CANDIDATE", "b" * 64, "title",
                               "resolved; no close\\n\\n" + marker, issue_number=77)
    sync.apply_actions("owner/repo", "token", [create, comment])
    assert len(calls) == 2
    assert calls[0][0] == "POST" and calls[0][1].endswith("/issues")
    assert calls[1][0] == "POST" and calls[1][1].endswith("/issues/77/comments")
    assert all("state" not in (call[2] or {}) for call in calls)


def test_apply_actions_skips_comment_with_existing_idempotency_marker(monkeypatch) -> None:
    calls = []
    marker = "<!-- quarantine-sync: fp=" + "c" * 64 + " as_of=2026-12-24 kind=EXPIRED -->"
    action = sync.IssueAction(
        "COMMENT", "c" * 64, "title", "repeat\\n\\n" + marker, issue_number=91
    )
    monkeypatch.setattr(sync, "_has_comment_marker", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        sync, "_api_request",
        lambda method, url, token, payload=None, timeout_sec=15:
        calls.append((method, url, payload)),
    )

    sync.apply_actions("owner/repo", "token", [action])

    assert calls == []


# ---------------------------------------------------------------------------
# --allow-actions filtering and applied-plan evidence
# ---------------------------------------------------------------------------


def test_parse_allowed_actions_normalizes_and_rejects_invalid() -> None:
    assert sync.parse_allowed_actions("create, comment ") == {"CREATE", "COMMENT"}

    with pytest.raises(ValueError, match="Unknown actions"):
        sync.parse_allowed_actions("CREATE,DELETE")

    with pytest.raises(ValueError, match="at least one action"):
        sync.parse_allowed_actions(" , ")


def test_sync_cli_allow_actions_filters_apply_and_plan_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding_new = _finding(
        file="tests/test_new.py", node="test_new", kind="EXPIRED",
        severity="FAIL", message="expired",
    )
    resolved_finding = _finding(
        file="tests/test_old.py", node="test_old", kind="EXPIRED",
        severity="FAIL", message="resolved",
    )
    resolved_fp = sync.make_fingerprint(resolved_finding)

    report_path = tmp_path / "report.json"
    plan_path = tmp_path / "plan.applied.json"
    report_path.write_text(
        json.dumps({"as_of": "2026-12-24", "findings": [finding_new]}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        sync,
        "list_open_quarantine_issues",
        lambda repo, token: {
            resolved_fp: {
                "number": 88,
                "title": "[quarantine-ttl] EXPIRED: test_old",
            }
        },
    )

    applied_actions: list[str] = []
    applied_payloads: list[dict[str, Any]] = []

    def fake_apply(repo: str, token: str, actions: list[sync.IssueAction]) -> None:
        applied_actions.extend(action.action for action in actions)
        applied_payloads.extend(
            {
                "action": action.action,
                "fingerprint": action.fingerprint,
                "title": action.title,
                "body": action.body,
                "issue_number": action.issue_number,
            }
            for action in actions
        )

    monkeypatch.setattr(sync, "apply_actions", fake_apply)
    monkeypatch.setenv("TEST_GH_TOKEN", "dummy-token")
    monkeypatch.setattr(sys, "argv", [
        "sync_quarantine_issues.py",
        "--report", str(report_path),
        "--repo", "org/repo",
        "--token-env", "TEST_GH_TOKEN",
        "--allow-actions", "CREATE,COMMENT",
        "--close-resolved",
        "--plan-out", str(plan_path),
        "--apply",
    ])

    assert sync.main() == 0
    saved_plan = json.loads(plan_path.read_text(encoding="utf-8"))

    assert saved_plan["schema_version"] == 1
    assert saved_plan["mode"] == "apply"
    assert saved_plan["automatic_close"] is False
    assert [item["action"] for item in saved_plan["actions"]] == ["CREATE"]
    assert applied_actions == ["CREATE"]
    assert saved_plan["actions"] == applied_payloads


def test_list_open_quarantine_issues_follows_link_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    page1_fp = sync.make_fingerprint(
        {"file": "tests/test_1.py", "node": "test_one", "kind": "EXPIRED"}
    )
    page2_fp = sync.make_fingerprint(
        {"file": "tests/test_2.py", "node": "test_two", "kind": "EXPIRED"}
    )
    calls: list[str] = []

    class FakeResponse:
        def __init__(self, payload: list[dict[str, Any]], link: str = "") -> None:
            self._payload = payload
            self.headers = {"Link": link}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self) -> bytes:
            return json.dumps(self._payload).encode("utf-8")

    def fake_urlopen(request, timeout=15):
        calls.append(request.full_url)
        if len(calls) == 1:
            return FakeResponse(
                [{"number": 1, "body": f"fingerprint: `{page1_fp}`"}],
                '<https://api.github.com/repos/org/repo/issues?page=2>; rel="next"',
            )
        return FakeResponse([{"number": 2, "body": f"fingerprint: `{page2_fp}`"}])

    monkeypatch.setattr(sync.urllib.request, "urlopen", fake_urlopen)
    found = sync.list_open_quarantine_issues("org/repo", "token")

    assert set(found) == {page1_fp, page2_fp}
    assert found[page2_fp]["number"] == 2
    assert len(calls) == 2


def test_list_open_quarantine_issues_fails_if_page_limit_truncates_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        headers = {
            "Link": '<https://api.github.com/repos/org/repo/issues?page=2>; rel="next"'
        }

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self) -> bytes:
            return b"[]"

    monkeypatch.setattr(sync.urllib.request, "urlopen", lambda request, timeout=15: FakeResponse())
    with pytest.raises(RuntimeError, match="incomplete fingerprint index"):
        sync.list_open_quarantine_issues("org/repo", "token", max_pages=1)


def test_comment_idempotency_lookup_follows_comment_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = "<!-- quarantine-sync: fp=" + "d" * 64 + " as_of=2026-12-24 kind=EXPIRED -->"
    calls: list[str] = []

    def fake_request(method, url, token, payload=None, timeout_sec=15):
        calls.append(url)
        if len(calls) == 1:
            return (
                [{"body": "an older comment"}],
                {"link": '<https://api.github.com/repos/org/repo/issues/91/comments?page=2>; rel="next"'},
            )
        return ([{"body": "same-day retry " + marker}], {})

    monkeypatch.setattr(sync, "_api_request_with_headers", fake_request)

    assert sync._has_comment_marker("org/repo", "token", 91, marker, "2026-12-24")
    assert len(calls) == 2

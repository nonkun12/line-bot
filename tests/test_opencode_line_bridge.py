import pytest

from core.opencode_line_bridge import (
    handle_opencode_line_command,
    parse_opencode_line_command,
)


@pytest.mark.parametrize(
    "message,expected",
    [
        ("/opencode status", {"action": "status"}),
        ("/oc status", {"action": "status"}),
        (
            "/opencode fix #123 --files=tests/test_example.py,core/example.py テストを修正する",
            {
                "action": "fix",
                "number": 123,
                "files": ["tests/test_example.py", "core/example.py"],
                "task": "テストを修正する",
            },
        ),
        (
            "/oc fix #123 --files=tests/test_example.py テストを修正する",
            {
                "action": "fix",
                "number": 123,
                "files": ["tests/test_example.py"],
                "task": "テストを修正する",
            },
        ),
    ],
)
def test_parse_supported_commands(message, expected):
    assert parse_opencode_line_command(message) == expected


@pytest.mark.parametrize(
    "message",
    [
        "/opencode",
        "/opencode merge #2216",
        "/opencode merge",
        "/opencode fix #0",
        "/opencode fix #1 extra",
        "/opencode fix #1 修正だけ",
        "/opencode fix #1 --files=../app.py 修正",
        "/opencode fix #1 --files=.github/workflows/x.py 修正",
        "/opencode fix #1 --files=core/approval.py 修正",
        "/opencode fix #1 --files=tests/a.py,tests/a.py 重複",
        "/opencode status extra",
        "/oc",
        "/oc merge #2216",
        "/oc fix #1 --files=core/approval.py 修正",
    ],
)
def test_reject_malformed_or_unsafe_commands(message):
    assert parse_opencode_line_command(message) is None


def test_unrelated_chat_is_not_intercepted():
    assert handle_opencode_line_command(
        "こんにちは",
        user_id="U1",
        token="token",
        repository="nonkun12/line-bot",
        owner_user_id="U1",
    ) is None


def test_unauthorized_line_user_cannot_dispatch():
    reply = handle_opencode_line_command(
        "/opencode fix #2216 --files=tests/test_example.py テストを修正する",
        user_id="U1",
        token="token",
        repository="nonkun12/line-bot",
        owner_user_id="U2",
    )
    assert "管理者" in reply


def test_status_is_read_only_and_needs_owner_allowlist():
    reply = handle_opencode_line_command(
        "/opencode status",
        user_id="U1",
        token="token",
        repository="nonkun12/line-bot",
        owner_user_id="U1",
    )
    assert "認証は有効" in reply


@pytest.mark.parametrize("command", [
    "/opencode fix #123 --files=tests/test_example.py テストを修正する",
    "/oc fix #123 --files=tests/test_example.py テストを修正する",
])
def test_dispatch_verifies_github_token_owner_and_posts_canonical_comment(monkeypatch, command):
    calls = []

    class Response:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = ""

        def json(self):
            return self._payload

    def fake_get(url, **kwargs):
        calls.append(("get", url))
        if url.endswith("/user"):
            return Response(200, {"login": "nonkun12"})
        return Response(200, {"state": "open"})

    def fake_post(url, **kwargs):
        calls.append(("post", url, kwargs["json"]["body"]))
        return Response(201, {"user": {"login": "nonkun12"}})

    monkeypatch.setattr("core.opencode_line_bridge.httpx.get", fake_get)
    monkeypatch.setattr("core.opencode_line_bridge.httpx.post", fake_post)
    reply = handle_opencode_line_command(
        command,
        user_id="U1",
        token="secret",
        repository="nonkun12/line-bot",
        owner_user_id="U1",
    )
    assert calls == [
        ("get", "https://api.github.com/user"),
        ("get", "https://api.github.com/repos/nonkun12/line-bot/issues/123"),
        (
            "post",
            "https://api.github.com/repos/nonkun12/line-bot/issues/123/comments",
            "/opencode fix --files=tests/test_example.py テストを修正する",
        ),
    ]
    assert "登録しました" in reply


def test_wrong_github_token_identity_fails_closed(monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {"login": "another-user"}

    monkeypatch.setattr("core.opencode_line_bridge.httpx.get", lambda *a, **k: Response())
    reply = handle_opencode_line_command(
        "/opencode fix #1 --files=tests/test_example.py 修正する",
        user_id="U1",
        token="secret",
        repository="nonkun12/line-bot",
        owner_user_id="U1",
    )
    assert "一致しません" in reply


def test_created_comment_with_malformed_response_is_reported_without_crashing(monkeypatch):
    class Response:
        def __init__(self, status_code):
            self.status_code = status_code
            self.text = ""

        def json(self):
            if self.status_code == 201:
                raise ValueError("invalid JSON")
            return {"login": "nonkun12"}

    def fake_get(url, **kwargs):
        if url.endswith("/user"):
            return Response(200)
        return type("IssueResponse", (), {
            "status_code": 200,
            "json": lambda self: {"state": "open"},
        })()

    monkeypatch.setattr("core.opencode_line_bridge.httpx.get", fake_get)
    monkeypatch.setattr("core.opencode_line_bridge.httpx.post", lambda *a, **k: Response(201))
    reply = handle_opencode_line_command(
        "/opencode fix #123 --files=tests/test_example.py 修正する",
        user_id="U1",
        token="secret",
        repository="nonkun12/line-bot",
        owner_user_id="U1",
    )
    assert "応答を検証できませんでした" in reply
    assert "受付ID" in reply


def test_github_comment_permission_denial_is_reported(monkeypatch):
    class Response:
        status_code = 200

        def __init__(self, url):
            self.url = url

        def json(self):
            return {"login": "nonkun12"} if self.url.endswith("/user") else {"state": "open"}

    def fake_get(url, **kwargs):
        return Response(url)

    class Denied:
        status_code = 403
        text = "forbidden"

    monkeypatch.setattr("core.opencode_line_bridge.httpx.get", fake_get)
    monkeypatch.setattr("core.opencode_line_bridge.httpx.post", lambda *a, **k: Denied())
    reply = handle_opencode_line_command(
        "/opencode fix #123 --files=tests/test_example.py 修正する",
        user_id="U1",
        token="secret",
        repository="nonkun12/line-bot",
        owner_user_id="U1",
    )
    assert "HTTP 403" in reply


def test_closed_issue_is_not_dispatched(monkeypatch):
    calls = []

    class Response:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    def fake_get(url, **kwargs):
        calls.append(url)
        if url.endswith("/user"):
            return Response({"login": "nonkun12"})
        return Response({"state": "closed"})

    monkeypatch.setattr("core.opencode_line_bridge.httpx.get", fake_get)
    monkeypatch.setattr(
        "core.opencode_line_bridge.httpx.post",
        lambda *a, **k: pytest.fail("closed issues must not receive comments"),
    )
    reply = handle_opencode_line_command(
        "/opencode fix #123 --files=tests/test_example.py 修正する",
        user_id="U1",
        token="secret",
        repository="nonkun12/line-bot",
        owner_user_id="U1",
    )
    assert "Openではありません" in reply
    assert len(calls) == 2

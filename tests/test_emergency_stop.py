import pathlib

import pytest

from core import emergency_stop


def test_request_retries_transient_transport_error(monkeypatch):
    calls = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"full_name":"nonkun12/line-bot"}'

    def fake_urlopen(request, timeout):
        calls.append((request.full_url, timeout))
        if len(calls) == 1:
            raise emergency_stop.urllib.error.URLError("temporary network failure")
        return Response()

    monkeypatch.setattr(emergency_stop.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(emergency_stop.time, "sleep", lambda _: None)

    status, payload = emergency_stop._request(
        "GET", "nonkun12/line-bot", "token", ""
    )

    assert status == 200
    assert payload == {"full_name": "nonkun12/line-bot"}
    assert len(calls) == 2


def test_request_still_fails_closed_after_transient_retries(monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(1)
        raise emergency_stop.urllib.error.URLError("temporary network failure")

    monkeypatch.setattr(emergency_stop.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(emergency_stop.time, "sleep", lambda _: None)

    with pytest.raises(RuntimeError, match="github_request_URLError"):
        emergency_stop._request("GET", "nonkun12/line-bot", "token", "")

    assert len(calls) == 3


def test_get_status_confirms_repository_before_checking_shared_ref(monkeypatch):
    calls = []
    def fake_request(method, repository, token, path, payload=None):
        calls.append((method, repository, path))
        if path == "":
            return 200, {"full_name": "nonkun12/line-bot"}
        return 200, {"ref": emergency_stop.STOP_REF}
    monkeypatch.setattr(emergency_stop, "_request", fake_request)
    assert emergency_stop.get_status("nonkun12/line-bot", "token") is True
    assert calls == [
        ("GET", "nonkun12/line-bot", ""),
        ("GET", "nonkun12/line-bot", "/git/ref/heads/control-tower-emergency-stop"),
    ]


def test_get_status_false_only_after_repository_is_confirmed(monkeypatch):
    def fake_request(method, repository, token, path, payload=None):
        if path == "":
            return 200, {"full_name": "nonkun12/line-bot"}
        return 404, {}
    monkeypatch.setattr(emergency_stop, "_request", fake_request)
    assert emergency_stop.get_status("nonkun12/line-bot", "token") is False

    monkeypatch.setattr(emergency_stop, "_request", lambda *a, **k: (404, {}))
    with pytest.raises(RuntimeError, match="repository_access_unconfirmed"):
        emergency_stop.get_status("nonkun12/line-bot", "token")

    monkeypatch.setattr(emergency_stop, "_request", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network")))
    with pytest.raises(RuntimeError):
        emergency_stop.get_status("nonkun12/line-bot", "token")


def test_activate_stop_creates_dedicated_ref(monkeypatch):
    calls = []
    def fake_request(method, repository, token, path, payload=None):
        calls.append((method, path, payload))
        if path.endswith("/main"):
            return 200, {"object": {"sha": "a" * 40}}
        return 201, {"ref": emergency_stop.STOP_REF}
    monkeypatch.setattr(emergency_stop, "_request", fake_request)
    assert emergency_stop.activate_stop("nonkun12/line-bot", "token") == "STOPPED"
    assert calls[1][2] == {"ref": emergency_stop.STOP_REF, "sha": "a" * 40}


def test_line_stop_requires_allowlisted_user(monkeypatch):
    monkeypatch.setenv("DEV_ALLOWED_USER_IDS", "U-authorized")
    monkeypatch.setattr(emergency_stop, "activate_stop", lambda *a: "STOPPED")
    assert "許可されていません" in emergency_stop.handle_line_command(
        "緊急STOP", "U-other", "token", "nonkun12/line-bot"
    )
    assert "有効化しました" in emergency_stop.handle_line_command(
        "緊急STOP", "U-authorized", "token", "nonkun12/line-bot"
    )


def test_line_resume_never_claims_execution_resumed(monkeypatch):
    monkeypatch.setenv("DEV_ALLOWED_USER_IDS", "U-authorized")
    monkeypatch.setattr(emergency_stop, "clear_stop", lambda *a: "CLEARED")
    reply = emergency_stop.handle_line_command(
        "緊急STOP解除", "U-authorized", "token", "nonkun12/line-bot"
    )
    assert "自動実行は再開しません" in reply


def test_local_stop_file_blocks(monkeypatch, tmp_path):
    stop_file = tmp_path / ".autonomous-loop.stop"
    monkeypatch.delenv("CONTROL_TOWER_KILL_SWITCH", raising=False)
    monkeypatch.delenv("AUTONOMOUS_STOP_FILE", raising=False)
    def fake_lstat(self):
        if self == stop_file:
            return None
        raise FileNotFoundError(str(self))
    monkeypatch.setattr(pathlib.Path, "lstat", fake_lstat)
    assert emergency_stop.local_stop_active(tmp_path) is True


def test_environment_kill_switch_blocks(monkeypatch, tmp_path):
    monkeypatch.setenv("CONTROL_TOWER_KILL_SWITCH", "true")
    assert emergency_stop.local_stop_active(tmp_path) is True


def test_request_retries_transient_http_503(monkeypatch):
    calls = []
    delays = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"full_name":"nonkun12/line-bot"}'

    def fake_urlopen(request, timeout):
        calls.append(1)
        if len(calls) < 3:
            raise emergency_stop.urllib.error.HTTPError(
                request.full_url, 503, "Service Unavailable", {}, None
            )
        return Response()

    monkeypatch.setattr(emergency_stop.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(emergency_stop.time, "sleep", delays.append)

    status, payload = emergency_stop._request(
        "GET", "nonkun12/line-bot", "token", ""
    )

    assert status == 200
    assert payload == {"full_name": "nonkun12/line-bot"}
    assert len(calls) == 3
    assert delays == [2, 8]


def test_request_fails_closed_after_transient_http_503_exhaustion(monkeypatch):
    calls = []
    delays = []

    def fake_urlopen(request, timeout):
        calls.append(1)
        raise emergency_stop.urllib.error.HTTPError(
            request.full_url, 503, "Service Unavailable", {}, None
        )

    monkeypatch.setattr(emergency_stop.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(emergency_stop.time, "sleep", delays.append)

    with pytest.raises(RuntimeError, match="github_http_503"):
        emergency_stop._request("GET", "nonkun12/line-bot", "token", "")

    assert len(calls) == 3
    assert delays == [2, 8]

def test_get_status_with_diagnostic_preserves_safe_error_code_and_fails_closed(monkeypatch):
    monkeypatch.setattr(
        emergency_stop,
        "get_status",
        lambda *args: (_ for _ in ()).throw(RuntimeError("github_http_403")),
    )
    blocked, error = emergency_stop.get_status_with_diagnostic(
        "nonkun12/line-bot", "token"
    )
    assert blocked is True
    assert error == "github_http_403"


def test_get_status_with_diagnostic_never_exposes_untrusted_error_text(monkeypatch):
    monkeypatch.setattr(
        emergency_stop,
        "get_status",
        lambda *args: (_ for _ in ()).throw(RuntimeError("token=secret value")),
    )
    blocked, error = emergency_stop.get_status_with_diagnostic(
        "nonkun12/line-bot", "token"
    )
    assert blocked is True
    assert error == "stop_status_unconfirmed"


def test_get_status_with_diagnostic_reports_clear_and_active(monkeypatch):
    monkeypatch.setattr(emergency_stop, "get_status", lambda *args: False)
    assert emergency_stop.get_status_with_diagnostic("nonkun12/line-bot", "token") == (False, None)
    monkeypatch.setattr(emergency_stop, "get_status", lambda *args: True)
    assert emergency_stop.get_status_with_diagnostic("nonkun12/line-bot", "token") == (True, None)


def test_get_status_with_diagnostic_rejects_unlisted_error_codes(monkeypatch):
    monkeypatch.setattr(
        emergency_stop,
        "get_status",
        lambda *args: (_ for _ in ()).throw(RuntimeError("private_internal_detail")),
    )
    blocked, error = emergency_stop.get_status_with_diagnostic(
        "nonkun12/line-bot", "token"
    )
    assert blocked is True
    assert error == "stop_status_unconfirmed"


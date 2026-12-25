from scripts.orca_shared_stop_readonly_diagnostic import diagnostic


def test_diagnostic_reports_running_without_execution():
    result = diagnostic(lambda _repo, _token: False, "nonkun12/line-bot", "token")
    assert result == {
        "diagnostic": "PASS",
        "stop_state": "RUNNING",
        "diagnostic_reason_code": "none",
        "execution_enabled": False,
        "queue_mutation": False,
    }


def test_diagnostic_reports_stopped_without_execution():
    result = diagnostic(lambda _repo, _token: True, "nonkun12/line-bot", "token")
    assert result["stop_state"] == "STOPPED"
    assert result["execution_enabled"] is False
    assert result["queue_mutation"] is False


def test_diagnostic_sanitizes_unrecognized_exception_message():
    result = diagnostic(
        lambda _repo, _token: (_ for _ in ()).throw(RuntimeError("Bearer secret-token")),
        "nonkun12/line-bot",
        "token",
    )
    assert result["diagnostic"] == "BLOCKED"
    assert result["stop_state"] == "UNVERIFIABLE"
    assert result["diagnostic_reason_code"] == "runtimeerror"
    assert "secret" not in str(result)

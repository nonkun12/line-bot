from scripts.github_pagination_diagnostics import (
    classify_pagination_failure,
    format_diagnostic,
)


def test_classifies_transient_server_error():
    assert classify_pagination_failure("HTTP 502: Bad Gateway") == "upstream_5xx"


def test_classifies_rate_limit():
    assert classify_pagination_failure("API rate limit exceeded") == "rate_limited"
    assert classify_pagination_failure("HTTP 403: secondary rate limit") == "rate_limited"


def test_classifies_auth_and_permission_denial():
    assert classify_pagination_failure("HTTP 403: Resource not accessible by integration") == "auth_or_permission_denied"


def test_classifies_transport_failure():
    assert classify_pagination_failure("Could not resolve host: api.github.com") == "transport_error"


def test_invalid_json_is_distinct_from_api_error():
    assert classify_pagination_failure("private response body", failure_kind="invalid_json") == "invalid_json"


def test_unknown_error_is_safe_and_does_not_echo_stderr():
    raw = "token=ghp_secret-value unexpected private response"
    reason = classify_pagination_failure(raw)
    diagnostic = format_diagnostic(endpoint="issues", attempt=2, reason=reason)
    assert diagnostic == "endpoint=issues reason=unknown_api_error attempt=2/3"
    assert "ghp_secret-value" not in diagnostic
    assert "private response" not in diagnostic


def test_invalid_endpoint_and_attempt_are_normalized():
    assert format_diagnostic(endpoint="https://api.github.com/secret", attempt=99, reason="nope") == (
        "endpoint=unknown reason=unknown_error attempt=0/3"
    )

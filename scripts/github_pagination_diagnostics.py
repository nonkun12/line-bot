"""Secret-safe diagnostics for bounded GitHub CLI pagination failures."""
from __future__ import annotations

import argparse
from pathlib import Path


def classify_pagination_failure(
    stderr: str, *, failure_kind: str = "api_error"
) -> str:
    """Return a stable reason code; never return or echo raw stderr."""
    if failure_kind == "invalid_json":
        return "invalid_json"
    if failure_kind != "api_error":
        return "unknown_error"

    message = stderr.casefold()
    if any(token in message for token in (
        "api rate limit exceeded", "secondary rate limit", "abuse detection",
        "http 429", "status 429",
    )):
        return "rate_limited"
    if any(token in message for token in (
        "authentication failed", "bad credentials", "http 401", "status 401",
        "http 403", "status 403", "resource not accessible by integration",
        "insufficient permission", "forbidden",
    )):
        return "auth_or_permission_denied"
    if any(token in message for token in (
        "http 500", "http 502", "http 503", "http 504",
        "status 500", "status 502", "status 503", "status 504",
        "bad gateway", "service unavailable", "gateway timeout",
    )):
        return "upstream_5xx"
    if any(token in message for token in (
        "could not resolve host", "connection timed out", "connection reset",
        "failed to connect", "network is unreachable", "tls handshake",
        "temporary failure in name resolution",
    )):
        return "transport_error"
    return "unknown_api_error"


def format_diagnostic(
    *, endpoint: str, attempt: int, reason: str
) -> str:
    """Format a bounded, non-sensitive diagnostic suitable for Actions logs."""
    safe_endpoint = endpoint if endpoint in {"issues", "pulls"} else "unknown"
    safe_attempt = attempt if 1 <= attempt <= 3 else 0
    allowed_reasons = {
        "invalid_json", "auth_or_permission_denied", "rate_limited",
        "upstream_5xx", "transport_error", "unknown_api_error", "unknown_error",
    }
    safe_reason = reason if reason in allowed_reasons else "unknown_error"
    return (
        f"endpoint={safe_endpoint} reason={safe_reason} "
        f"attempt={safe_attempt}/3"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stderr-file", required=True)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--attempt", required=True, type=int)
    parser.add_argument(
        "--failure-kind", choices=("api_error", "invalid_json"), default="api_error"
    )
    args = parser.parse_args()

    try:
        # Read only a bounded prefix; raw stderr is classified, never emitted.
        stderr = Path(args.stderr_file).read_bytes()[:8192].decode("utf-8", errors="replace")
    except OSError:
        stderr = ""
    reason = classify_pagination_failure(stderr, failure_kind=args.failure_kind)
    print(format_diagnostic(endpoint=args.endpoint, attempt=args.attempt, reason=reason))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

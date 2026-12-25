"""Read-only diagnostic for the shared Emergency STOP marker."""
from __future__ import annotations

import json
import os
import re

from core.emergency_stop import get_status


def diagnostic(get_status_fn, repository: str, token: str) -> dict[str, object]:
    try:
        stopped = get_status_fn(repository, token)
    except Exception as exc:
        detail = str(exc).strip()
        reason = detail if re.fullmatch(r"[a-z0-9_]{1,80}", detail) else type(exc).__name__.casefold()
        return {
            "diagnostic": "BLOCKED",
            "stop_state": "UNVERIFIABLE",
            "diagnostic_reason_code": reason,
            "execution_enabled": False,
            "queue_mutation": False,
        }
    return {
        "diagnostic": "PASS",
        "stop_state": "STOPPED" if stopped else "RUNNING",
        "diagnostic_reason_code": "none",
        "execution_enabled": False,
        "queue_mutation": False,
    }


def main() -> int:
    result = diagnostic(
        get_status,
        os.environ.get("GITHUB_REPOSITORY", ""),
        os.environ.get("GITHUB_TOKEN", ""),
    )
    print(json.dumps(result, sort_keys=True))
    return 0 if result["diagnostic"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())

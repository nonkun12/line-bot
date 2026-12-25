"""Read-only diagnostic for the shared Emergency STOP marker."""
from __future__ import annotations

import json
import os
import re
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

# Load the narrow STOP module by file path. Importing ``core.emergency_stop``
# first executes core/__init__.py, which pulls optional LangGraph dependencies
# unrelated to this read-only diagnostic.
_STOP_MODULE_PATH = Path(__file__).resolve().parents[1] / "core" / "emergency_stop.py"
_STOP_SPEC = spec_from_file_location("orca_shared_emergency_stop", _STOP_MODULE_PATH)
if _STOP_SPEC is None or _STOP_SPEC.loader is None:
    raise ImportError("emergency_stop_module_unavailable")
_STOP_MODULE = module_from_spec(_STOP_SPEC)
_STOP_SPEC.loader.exec_module(_STOP_MODULE)
get_status = _STOP_MODULE.get_status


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

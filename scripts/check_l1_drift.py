"""Record L1/L2 environment drift and detect ignored test dependencies."""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

EXPECTED_PYTHON_MINOR = "3.13"
RELEVANT_IGNORED_PREFIXES = ("tests/", "test/", "fixtures/", "config/")
RELEVANT_IGNORED_NAMES = {".env", ".env.test", "pytest.ini.local"}


def git(*args: str) -> list[str]:
    result = subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def main() -> int:
    untracked = git("ls-files", "--others", "--exclude-standard")
    ignored = git("ls-files", "--others", "--ignored", "--exclude-standard")
    relevant_ignored = [
        path for path in ignored
        if path.startswith(RELEVANT_IGNORED_PREFIXES) or Path(path).name in RELEVANT_IGNORED_NAMES
    ]
    version = platform.python_version()
    snapshot: dict[str, Any] = {
        "schema_version": 1,
        "python": version,
        "python_minor": ".".join(version.split(".")[:2]),
        "expected_l2_python_minor": EXPECTED_PYTHON_MINOR,
        "python_minor_matches_l2": ".".join(version.split(".")[:2]) == EXPECTED_PYTHON_MINOR,
        "platform": platform.platform(),
        "tz": os.environ.get("TZ", ""),
        "lc_all": os.environ.get("LC_ALL", ""),
        "lang": os.environ.get("LANG", ""),
        "pythonhashseed": os.environ.get("PYTHONHASHSEED", ""),
        "python_dontwritebytecode": os.environ.get("PYTHONDONTWRITEBYTECODE", ""),
        "untracked_files": untracked,
        "ignored_relevant_files": relevant_ignored,
        "tracked_mode_or_rename_summary": bool(git("diff", "--summary")),
        "decision": "HALT" if untracked or relevant_ignored else "PASS",
    }
    output = Path(".loop_state/l1_env_check.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    temporary.write_text(json.dumps(snapshot, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    temporary.replace(output)
    print(json.dumps(snapshot, sort_keys=True))
    return 1 if snapshot["decision"] == "HALT" else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Run the exact unprivileged Goal Worker sandbox readiness probe."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from scripts.autonomous_worker_sandbox import WorkerSandboxError, probe_worker_sandbox


def main() -> int:
    try:
        report = probe_worker_sandbox(Path.cwd())
    except WorkerSandboxError as exc:
        print(f"WORKER_SANDBOX_PROBE=BLOCKED reason={exc}")
        return 1
    print("WORKER_SANDBOX_PROBE=PASS " + json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

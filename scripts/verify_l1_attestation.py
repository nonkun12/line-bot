"""Verify an optional L1 receipt against an independently recomputed L2 diff."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from check_test_tampering import CHECKER_VERSION

HEX40 = re.compile(r"[0-9a-f]{40}")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout


def verify(receipt_path: Path, *, base_sha: str, head_sha: str) -> dict[str, Any]:
    result = {"status": "BLOCKED", "receipt_present": receipt_path.is_file()}
    if not receipt_path.is_file():
        result["reason"] = "l1_receipt_absent_l2_must_continue_independently"
        return result
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        if not isinstance(receipt, dict):
            raise ValueError("receipt_root_invalid")
        actual_base = git("rev-parse", "--verify", f"{base_sha}^{{commit}}").strip()
        actual_head = git("rev-parse", "--verify", f"{head_sha}^{{commit}}").strip()
        patch = git("diff", "--no-ext-diff", "--no-renames", actual_base + "..." + actual_head)
        digest = hashlib.sha256(patch.encode("utf-8")).hexdigest()
        valid = (
            HEX40.fullmatch(actual_base) and HEX40.fullmatch(actual_head)
            and receipt.get("schema_version") == 1
            and receipt.get("receipt_type") == "optional_l1_pre_gate"
            and receipt.get("l1_decision") == "PASS"
            and receipt.get("base_sha") == actual_base
            and receipt.get("head_sha") == actual_head
            and receipt.get("diff_sha256") == digest
            and receipt.get("pytest_exit_code") == 0
            and receipt.get("tamper_checker_version") == CHECKER_VERSION
            and receipt.get("tamper_status") == "CLEAR"
            and receipt.get("authority") == {
                "merge": False, "patch": False, "dispatch": False, "deploy": False
            }
        )
        result.update(status="MATCH" if valid else "MISMATCH",
                      reason="l1_receipt_matches_l2_diff" if valid else "l1_receipt_mismatch",
                      base_sha=actual_base, head_sha=actual_head, diff_sha256=digest)
    except Exception as exc:
        result["reason"] = type(exc).__name__
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, default=Path(".loop_state/l1_attestation.json"))
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--head-sha", required=True)
    args = parser.parse_args()
    result = verify(args.receipt, base_sha=args.base_sha, head_sha=args.head_sha)
    print(json.dumps(result, sort_keys=True))
    # An absent receipt is informational: L2 must still execute its own checks.
    return 0 if result["status"] in {"MATCH", "BLOCKED"} and not result.get("receipt_present") else (
        0 if result["status"] == "MATCH" else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())

"""Fail-closed STOP and Global HOLD recheck before REA evidence reconciliation."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from core.emergency_stop import get_status
from scripts.global_hold_control import evaluate_global_hold_issue


def evaluate_finalization_guard(
    global_hold_payload: Any,
    *,
    emergency_stop_active: object,
    issue_number: int = 1786,
) -> dict[str, Any]:
    """Permit evidence reconciliation only when STOP is inactive and Global HOLD is clear."""
    blocked = {
        "allowed": False,
        "status": "BLOCKED",
        "reason_code": "stop_or_global_hold_active_or_unverified",
        "emergency_stop_active": None,
        "global_hold_state": "UNKNOWN_BLOCKED",
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    if emergency_stop_active is not False:
        return {**blocked, "emergency_stop_active": emergency_stop_active if isinstance(emergency_stop_active, bool) else None}
    hold = evaluate_global_hold_issue(global_hold_payload, issue_number=issue_number, owner="nonkun12")
    if hold.get("dispatch") != "true" or hold.get("state") != "CLEAR":
        return {**blocked, "emergency_stop_active": False, "global_hold_state": hold.get("state", "UNKNOWN_BLOCKED")}
    return {
        "allowed": True,
        "status": "PASS",
        "reason_code": "emergency_stop_inactive_and_global_hold_clear",
        "emergency_stop_active": False,
        "global_hold_state": "CLEAR",
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--issue-file", required=True)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    parser.add_argument("--issue-number", type=int, default=1786)
    args = parser.parse_args()
    try:
        token = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
        if not token or not args.repo:
            raise RuntimeError("STOP state credentials or repository identity missing")
        payload = json.loads(Path(args.issue_file).read_text(encoding="utf-8"))
        stop_active = get_status(args.repo, token)
        result = evaluate_finalization_guard(
            payload,
            emergency_stop_active=stop_active,
            issue_number=args.issue_number,
        )
    except Exception as exc:
        result = {
            "allowed": False,
            "status": "BLOCKED",
            "reason_code": "finalization_guard_unverified:" + type(exc).__name__,
            "emergency_stop_active": None,
            "global_hold_state": "UNKNOWN_BLOCKED",
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }
    print("REA_FINALIZATION_GUARD=" + result["status"])
    print("REA_FINALIZATION_GUARD_REASON=" + result["reason_code"])
    if result["status"] == "PASS":
        print("emergency_stop=INACTIVE global_hold=CLEAR")
    return 0 if result["allowed"] is True else 1


if __name__ == "__main__":
    raise SystemExit(main())

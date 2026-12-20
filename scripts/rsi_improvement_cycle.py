"""Bounded RSI cycle planner: turn measured bottlenecks into verified next-loop work.

This component plans and records a recursive improvement cycle. It does not
apply patches, dispatch jobs, release holds, merge, or deploy.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

# Verification evidence and human/task-bound approval are distinct gates.
REQUIRED_GATES = ("tests_passed", "independent_review_passed", "rea_passed")


def build_improvement_cycle(efficiency_report: Any, verification: Any, approval: Any) -> dict[str, Any]:
    report = efficiency_report if isinstance(efficiency_report, dict) else {}
    verification = verification if isinstance(verification, dict) else {}
    approval = approval if isinstance(approval, dict) else {}
    recommendations = report.get("recommendations")
    if not isinstance(recommendations, list):
        recommendations = []

    candidates = [
        item for item in recommendations
        if isinstance(item, dict)
        and item.get("code") not in ("NO_CONFIRMED_BOTTLENECK",)
        and isinstance(item.get("evidence"), dict)
    ]
    candidates.sort(key=lambda item: ({"high": 0, "medium": 1, "low": 2}.get(item.get("priority"), 3), str(item.get("code", ""))))
    selected = candidates[0] if candidates else None

    gates = {name: verification.get(name) is True for name in REQUIRED_GATES}
    approval_present = approval.get("approved") is True
    authorized = bool(selected) and all(gates.values()) and approval_present
    if not selected:
        stage = "OBSERVE"
        next_action = "Collect sufficient run history; no confirmed bottleneck is available."
    elif not all(gates.values()):
        stage = "VERIFY"
        next_action = "Complete every required test, independent review, and REA gate; do not reinject yet."
    elif not approval_present:
        stage = "PROPOSE"
        next_action = "Present the evidence-backed improvement proposal for explicit task-bound approval."
    else:
        stage = "REINJECT_READY"
        next_action = "Create a task-bound next-loop work item from this verified and approved proposal."

    return {
        "schema_version": 1,
        "cycle": ["OBSERVE", "DIAGNOSE", "PROPOSE", "VERIFY", "LEARN", "REINJECT"],
        "stage": stage,
        "selected_proposal": selected,
        "verification_gates": gates,
        "approval_present": approval_present,
        "next_action": next_action,
        "reinject_authorized": authorized,
        "patch_authorized": False,
        "dispatch_allowed": False,
        "merge_deploy_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--efficiency-report", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        report = json.loads(Path(args.efficiency_report).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        report = {}
    result = build_improvement_cycle(report, {}, {})
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"stage": result["stage"], "reinject_authorized": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

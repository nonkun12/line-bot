"""Bounded recursive-parallel self-improvement planner.

Creates diverse, independent improvement lanes and cross-review assignments.
It plans work only: it cannot patch, dispatch, approve, merge, or deploy.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

REQUIRED_GATES = ("tests_passed", "independent_review_passed", "rea_passed")
MAX_PARALLEL_LANES = 3
LANE_BY_CODE = {
    "QUEUE_WAIT": "orchestration",
    "LONG_WORKFLOW_RUNTIME": "test_efficiency",
    "REPEATED_FAILURE": "reliability_recovery",
    "REPEATED_BLOCK": "admission_reliability",
}


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _proposal_id(item: dict[str, Any]) -> str:
    raw = json.dumps(
        {"code": item.get("code"), "evidence": item.get("evidence")},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_improvement_cycle(
    efficiency_report: Any,
    verification: Any,
    approval: Any,
    prior_cycles: Any = None,
    cross_review_evidence: Any = None,
) -> dict[str, Any]:
    report, verification, approval = map(_dict, (efficiency_report, verification, approval))
    recommendations = report.get("recommendations")
    if not isinstance(recommendations, list):
        recommendations = []
    history = prior_cycles if isinstance(prior_cycles, list) else []
    # History is decision input: malformed records must never silently become
    # an empty history, otherwise rejected work can be proposed again.
    rejected = set()
    for row in history:
        if not isinstance(row, dict):
            raise ValueError("prior_cycle_record_invalid")
        proposal_id, outcome = row.get("proposal_id"), row.get("outcome")
        if (not isinstance(proposal_id, str) or len(proposal_id) != 64
                or any(char not in "0123456789abcdef" for char in proposal_id)
                or outcome not in ("rejected", "ineffective", "accepted", "effective")):
            raise ValueError("prior_cycle_record_invalid")
        if outcome in ("rejected", "ineffective"):
            rejected.add(proposal_id)

    candidates = []
    for item in recommendations:
        if not isinstance(item, dict) or not isinstance(item.get("evidence"), dict):
            continue
        code = item.get("code")
        if code not in LANE_BY_CODE:
            continue
        proposal_id = _proposal_id(item)
        if proposal_id in rejected:
            continue
        candidates.append((item, proposal_id))
    candidates.sort(key=lambda pair: (
        {"high": 0, "medium": 1, "low": 2}.get(pair[0].get("priority"), 3),
        pair[0].get("code", ""),
        pair[1],
    ))

    lanes = []
    seen_lanes = set()
    for item, proposal_id in candidates:
        lane = LANE_BY_CODE[item["code"]]
        if lane in seen_lanes:
            continue
        seen_lanes.add(lane)
        lanes.append({
            "lane": lane,
            "proposal_id": proposal_id,
            "code": item["code"],
            "priority": item.get("priority", "unknown"),
            "proposal": item.get("proposal", ""),
            "evidence": item["evidence"],
            "guardrail": item.get("guardrail", ""),
            "independent": True,
            "execution_status": "PLANNED_NOT_STARTED",
        })
        if len(lanes) == MAX_PARALLEL_LANES:
            break

    supplied_reviews = cross_review_evidence if isinstance(cross_review_evidence, list) else []
    cross_reviews = []
    for lane in lanes:
        reviewers = [other["lane"] for other in lanes if other["lane"] != lane["lane"]]
        matching = next((row for row in supplied_reviews
                         if isinstance(row, dict) and row.get("proposal_id") == lane["proposal_id"]), {})
        reviewer_lanes = matching.get("reviewer_lanes", [])
        if not isinstance(reviewer_lanes, list):
            reviewer_lanes = []
        reviewer_lanes = sorted(set(x for x in reviewer_lanes if isinstance(x, str) and x in reviewers))
        cross_reviews.append({
            "proposal_id": lane["proposal_id"],
            "owner_lane": lane["lane"],
            "reviewer_lanes": reviewer_lanes,
            "review_required": bool(reviewers),
            "status": "PASSED" if matching.get("status") == "PASSED" and reviewer_lanes else "PENDING",
        })

    gates = {name: verification.get(name) is True for name in REQUIRED_GATES}
    approval_ids = approval.get("proposal_ids", [])
    expected_ids = sorted(row["proposal_id"] for row in lanes)
    if approval_ids == "ALL_CURRENT":
        approval_batch_matches = bool(expected_ids)
    elif isinstance(approval_ids, list):
        approval_batch_matches = (
            all(isinstance(item, str) for item in approval_ids)
            and sorted(approval_ids) == expected_ids
        )
    else:
        approval_batch_matches = False
    approval_present = (
        approval.get("approved") is True
        and isinstance(approval.get("task_id"), str) and bool(approval["task_id"].strip())
        and approval_batch_matches
    )
    all_gates = all(gates.values())
    cross_review_complete = bool(cross_reviews) and all(row["status"] == "PASSED" for row in cross_reviews)

    if not lanes:
        stage = "OBSERVE"
        next_action = "Collect more evidence or generate a new candidate; no eligible lane remains."
    elif not all_gates:
        stage = "PARALLEL_VERIFY"
        next_action = "Run independent verification for each lane in parallel; preserve all required checks."
    elif not cross_review_complete:
        stage = "CROSS_REVIEW"
        next_action = "Obtain cross-review from independent lanes; owners cannot approve their own proposals."
    elif not approval_present:
        stage = "PROPOSE"
        next_action = "Request task-bound approval bound to the exact proposal IDs and task."
    else:
        stage = "REINJECT_READY"
        next_action = "Prepare a signed, task-bound next-cycle work item; dispatch remains separately gated."

    reinject_ready = bool(lanes) and all_gates and cross_review_complete and approval_present
    return {
        "schema_version": 2,
        "cycle": ["OBSERVE", "DIAGNOSE", "PARALLEL_PROPOSE", "PARALLEL_VERIFY",
                  "CROSS_REVIEW", "LEARN", "REINJECT"],
        "stage": stage,
        "parallelism": min(len(lanes), MAX_PARALLEL_LANES),
        "parallel_lanes": lanes,
        "cross_reviews": cross_reviews,
        "verification_gates": gates,
        "approval_present": approval_present,
        "approval_task_id": approval.get("task_id") if approval_present else None,
        "approved_proposal_ids": expected_ids if approval_present else [],
        "cross_review_complete": cross_review_complete,
        "reinject_authorized": reinject_ready,
        "rejected_prior_proposals": len(rejected),
        "next_action": next_action,
        "patch_authorized": False,
        "dispatch_allowed": False,
        "merge_deploy_authorized": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--efficiency-report", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--prior-cycles")
    parser.add_argument("--verification-json")
    parser.add_argument("--approval-json")
    parser.add_argument("--cross-review-json")
    args = parser.parse_args()
    try:
        report = json.loads(Path(args.efficiency_report).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        report = {}
    history: list[dict[str, Any]] = []
    verification: dict[str, Any] = {}
    approval: dict[str, Any] = {}
    cross_reviews: list[dict[str, Any]] = []
    try:
        if args.prior_cycles:
            history = json.loads(Path(args.prior_cycles).read_text(encoding="utf-8"))
            if not isinstance(history, list):
                raise ValueError("prior_cycle_history_invalid")
        if args.verification_json:
            verification = json.loads(Path(args.verification_json).read_text(encoding="utf-8"))
            if not isinstance(verification, dict):
                raise ValueError("verification_evidence_invalid")
        if args.approval_json:
            approval = json.loads(Path(args.approval_json).read_text(encoding="utf-8"))
            if not isinstance(approval, dict):
                raise ValueError("approval_evidence_invalid")
        if args.cross_review_json:
            cross_reviews = json.loads(Path(args.cross_review_json).read_text(encoding="utf-8"))
            if not isinstance(cross_reviews, list):
                raise ValueError("cross_review_evidence_invalid")
        result = build_improvement_cycle(report, verification, approval, history, cross_reviews)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        result = {
            "schema_version": 2, "stage": "EVIDENCE_INVALID",
            "parallelism": 0, "parallel_lanes": [], "cross_reviews": [],
            "reinject_authorized": False, "approval_present": False,
            "patch_authorized": False, "dispatch_allowed": False,
            "merge_deploy_authorized": False, "failure_reason": str(exc),
        }
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"stage": result["stage"], "parallelism": result["parallelism"],
                      "reinject_authorized": result["reinject_authorized"]}))
    return 0 if result["stage"] not in {"HISTORY_INVALID", "EVIDENCE_INVALID"} else 2


if __name__ == "__main__":
    raise SystemExit(main())

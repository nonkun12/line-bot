"""Read-only health monitor for the distributed autonomous loop.

This module never dispatches workflows, changes queue/recovery state, or grants
execution permission. Missing, stale, or unverifiable evidence is BLOCKED.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Conservative ceiling: an older durable snapshot cannot support a healthy PASS.
# This is a monitoring safety bound, not a claim about the normal writer cadence.
MAX_STATE_AGE_HOURS = 24
MAX_FUTURE_CLOCK_SKEW_SECONDS = 300
SHA_RE = re.compile(r"[0-9a-f]{40}")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def load_json(path: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def github_blob_sha(contents_response: Any) -> str | None:
    if not isinstance(contents_response, dict) or contents_response.get("encoding") != "base64":
        return None
    content = contents_response.get("content")
    if not isinstance(content, str):
        return None
    try:
        raw = base64.b64decode(content, validate=False)
    except (ValueError, TypeError):
        return None
    header = f"blob {len(raw)}\0".encode("ascii")
    return hashlib.sha1(header + raw).hexdigest()


def decode_github_contents(payload: Any) -> Any:
    if not isinstance(payload, dict) or payload.get("encoding") != "base64":
        return None
    content = payload.get("content")
    if not isinstance(content, str):
        return None
    try:
        return json.loads(base64.b64decode(content, validate=False).decode("utf-8"))
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return None


def normalize_actions_runs(payload: Any) -> dict[str, Any] | None:
    """Normalize either a single Actions response or gh --paginate --slurp pages."""
    if isinstance(payload, dict):
        return payload
    if not isinstance(payload, list) or not payload:
        return None
    combined: list[Any] = []
    for page in payload:
        if not isinstance(page, dict) or not isinstance(page.get("workflow_runs"), list):
            return None
        combined.extend(page["workflow_runs"])
    return {"workflow_runs": combined}


def evaluate_schedule_slots(
    runs: list[dict[str, Any]],
    started_at: str,
    grace_minutes: int = 4,
    scheduler_decisions: Any = None,
    schedule_enabled: bool | None = True,
) -> dict[str, Any]:
    """Check expected slots, or report an intentional schedule pause."""
    if schedule_enabled is False:
        return {
            "status": "PAUSED",
            "checked_slots": 0,
            "confirmed_slots": [],
            "safe_skips": [],
            "held_slots": [],
            "missing_slots": [],
            "pending_slots": [],
            "grace_minutes": grace_minutes,
            "detail": "30-minute scheduler intentionally paused pending strict single-worker completion, patch, same-run independent REA PASS, and durable read-back",
        }
    if schedule_enabled is not True:
        return {
            "status": "BLOCKED",
            "checked_slots": 0,
            "missing_slots": [],
            "detail": "scheduler configuration could not be verified",
        }
    from datetime import timedelta

    now = parse_utc(started_at)
    if now is None:
        return {"status": "BLOCKED", "checked_slots": 0, "missing_slots": [],
                "detail": "invalid monitor timestamp"}
    # v2 is frozen and intentionally excluded from current health evidence.
    scheduler_paths = {".github/workflows/distributed-loop-v3-30m-scheduler.yml"}
    loop_id = 369890295
    schedulers = [r for r in runs if r.get("path") in scheduler_paths]
    loops = [r for r in runs if r.get("workflow_id") == loop_id]
    decisions = scheduler_decisions if isinstance(scheduler_decisions, dict) else {}
    # The production scheduler runs at :19 and :49 UTC, not every five minutes.
    # GitHub may surface the scheduled run up to two minutes before the nominal
    # slot, so match that bounded early window while retaining the normal grace.
    slot_interval_minutes = 30
    scheduled_minutes = (17, 47)

    def nearest_scheduled_slot(value):
        hour = value.replace(minute=0, second=0, microsecond=0)
        candidates = [
            hour + timedelta(hours=offset, minutes=minute)
            for offset in (-1, 0, 1)
            for minute in scheduled_minutes
        ]
        return min(candidates, key=lambda candidate: abs((candidate - value).total_seconds()))

    hour = now.replace(minute=0, second=0, microsecond=0)
    candidates = [
        hour + timedelta(hours=offset, minutes=minute)
        for offset in (-1, 0, 1)
        for minute in scheduled_minutes
    ]
    elapsed_slots = [candidate for candidate in candidates if candidate <= now]
    cursor = max(elapsed_slots)
    upcoming_slots = [candidate for candidate in candidates if candidate > now]
    if upcoming_slots and min(upcoming_slots) - now <= timedelta(minutes=grace_minutes):
        cursor = min(upcoming_slots)

    # A newly installed scheduler cannot be expected to have run in slots before
    # its first observed scheduled execution. Keep the full 24h BLOCKED window
    # when no scheduled execution has ever been observed.
    window_start = now - timedelta(hours=24)
    schedule_starts = [
        parsed for run in schedulers
        if run.get("event") == "schedule"
        and (parsed := parse_utc(run.get("created_at"))) is not None
        and parsed >= window_start - timedelta(minutes=2)
    ]
    if schedule_starts:
        first_slot = nearest_scheduled_slot(min(schedule_starts))
        window_start = max(window_start, first_slot)
    missing, pending, confirmed, safe_skips, held_slots = [], [], [], [], []
    allowed = {
        "DISPATCHED", "SKIPPED_ACTIVE_LOOP", "SKIPPED_RECENT_SCHEDULER_RUN", "SKIPPED_KILL_SWITCH",
        "SKIPPED_BILLING_GUARD", "SKIPPED_GLOBAL_HOLD_ACTIVE",
        "SKIPPED_GLOBAL_HOLD_UNVERIFIED", "SKIPPED_GLOBAL_HOLD_UNREADABLE",
        "DISPATCH_UNCONFIRMED",
    }

    while cursor >= window_start:
        deadline = cursor + timedelta(minutes=grace_minutes)
        matches = [
            r for r in schedulers
            if r.get("event") == "schedule"
            and (created := parse_utc(r.get("created_at"))) is not None
            and cursor - timedelta(minutes=2) <= created <= deadline
        ]
        if not matches:
            if now < deadline:
                pending.append(cursor.isoformat())
            else:
                missing.append({"slot": cursor.isoformat(), "status": "SCHEDULER_MISSING"})
        else:
            scheduler = min(
                matches,
                key=lambda r: abs((parse_utc(r["created_at"]) - cursor).total_seconds()),
            )
            scheduler_run_id = str(scheduler.get("id", ""))
            envelope = decisions.get(scheduler_run_id)
            if not isinstance(envelope, dict) or envelope.get("artifact_status") != "available":
                missing.append({
                    "slot": cursor.isoformat(),
                    "status": "LEGACY_UNVERIFIED" if envelope is None else ("DECISION_ARTIFACT_INVALID" if envelope.get("artifact_status") == "invalid" else "DECISION_ARTIFACT_UNAVAILABLE"),
                    "scheduler_run_id": scheduler.get("id"),
                })
                cursor -= timedelta(minutes=slot_interval_minutes)
                continue
            record = envelope.get("record")
            decision = record.get("decision") if isinstance(record, dict) else None
            created_at = parse_utc(record.get("created_at")) if isinstance(record, dict) else None
            scheduler_started = (
                parse_utc(scheduler.get("run_started_at"))
                or parse_utc(scheduler.get("created_at"))
            )
            valid_record = (
                isinstance(record, dict)
                and type(record.get("schema_version")) is int
                and record.get("schema_version") == 1
                and str(record.get("scheduler_run_id", "")) == scheduler_run_id
                and str(record.get("request_id", "")) == scheduler_run_id
                and type(record.get("run_attempt")) is int
                and record.get("run_attempt") == scheduler.get("run_attempt", 1)
                and record.get("execution_approval") == "DENY"
                and record.get("policy_dispatch") == "30m_scheduler"
                and record.get("head_sha") == scheduler.get("head_sha")
                and created_at is not None
                and scheduler_started is not None
                and created_at >= scheduler_started - timedelta(minutes=5)
                and created_at <= now + timedelta(minutes=5)
                and (created_at - scheduler_started).total_seconds() <= 900
                and isinstance(decision, str)
                and decision in allowed
            )
            if not valid_record:
                missing.append({
                    "slot": cursor.isoformat(), "status": "DECISION_ARTIFACT_INVALID",
                    "scheduler_run_id": scheduler.get("id"),
                })
            elif decision == "DISPATCH_UNCONFIRMED":
                missing.append({
                    "slot": cursor.isoformat(), "status": "DISPATCH_UNCONFIRMED",
                    "scheduler_run_id": scheduler.get("id"),
                })
            elif decision == "DISPATCHED":
                child_id = record.get("child_loop_run_id")
                child = next((
                    r for r in loops
                    if str(r.get("id", "")) == str(child_id)
                    and f"request_id={scheduler_run_id}" in str(
                        r.get("display_title") or r.get("name") or ""
                    )
                ), None)
                if child is None or not child_id:
                    missing.append({
                        "slot": cursor.isoformat(), "status": "DISPATCH_UNCONFIRMED",
                        "scheduler_run_id": scheduler.get("id"),
                    })
                elif child.get("status") in {"queued", "in_progress"}:
                    pending.append({
                        "slot": cursor.isoformat(),
                        "scheduler_run_id": scheduler.get("id"),
                        "loop_run_id": child.get("id"),
                        "loop_status": child.get("status"),
                        "detail": "Child Loop is still running; task outcome is not yet confirmed",
                    })
                elif child.get("status") == "completed" and child.get("conclusion") == "success":
                    confirmed.append({
                        "slot": cursor.isoformat(),
                        "scheduler_run_id": scheduler.get("id"),
                        "loop_run_id": child.get("id"),
                        "loop_status": child.get("status"),
                        "loop_conclusion": child.get("conclusion"),
                    })
                else:
                    missing.append({
                        "slot": cursor.isoformat(),
                        "status": "CHILD_LOOP_FAILED" if child.get("conclusion") == "failure" else "CHILD_LOOP_NOT_SUCCESSFUL",
                        "scheduler_run_id": scheduler.get("id"),
                        "loop_run_id": child.get("id"),
                        "loop_status": child.get("status"),
                        "loop_conclusion": child.get("conclusion"),
                    })
            elif decision == "SKIPPED_ACTIVE_LOOP":
                active_id = record.get("active_loop_run_id")
                active_status = record.get("active_loop_status_at_decision")
                active_loop = next((r for r in loops if str(r.get("id", "")) == str(active_id)), None)
                active_created = parse_utc(record.get("active_loop_created_at"))
                active_observed = parse_utc(record.get("active_loop_observed_at"))
                actual_created = parse_utc(active_loop.get("created_at")) if active_loop else None
                scheduler_created = parse_utc(scheduler.get("created_at"))
                completion_time = (
                    parse_utc(active_loop.get("completed_at") or active_loop.get("updated_at"))
                    if active_loop else None
                )
                was_active_at_decision = (
                    bool(active_id)
                    and active_status in {"queued", "in_progress"}
                    and record.get("active_loop_workflow_id") == loop_id
                    and active_loop is not None
                    and active_created is not None
                    and actual_created is not None
                    and active_created == actual_created
                    and active_observed is not None
                    and scheduler_created is not None
                    and scheduler_created <= active_observed <= created_at
                    and active_created <= active_observed
                    and (
                        active_loop.get("status") in {"queued", "in_progress"}
                        or (completion_time is not None and completion_time > active_observed)
                    )
                )
                if not was_active_at_decision:
                    missing.append({
                        "slot": cursor.isoformat(), "status": "UNVERIFIED_ACTIVE_LOOP_SKIP",
                        "scheduler_run_id": scheduler.get("id"),
                    })
                else:
                    safe_skips.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision, "active_loop_run_id": active_id,
                    })
            elif decision == "SKIPPED_KILL_SWITCH":
                if (
                    record.get("kill_switch_active") is True
                    and record.get("skip_reason") in {"CONTROL_TOWER_KILL_SWITCH", "STOP_FILE"}
                ):
                    safe_skips.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision, "reason": record.get("skip_reason"),
                    })
                    held_slots.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision,
                    })
                else:
                    missing.append({
                        "slot": cursor.isoformat(), "status": "UNVERIFIED_KILL_SWITCH_SKIP",
                        "scheduler_run_id": scheduler.get("id"),
                    })
            elif decision == "SKIPPED_BILLING_GUARD":
                if record.get("repository_visibility") in {"private", "internal"}:
                    safe_skips.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision, "reason": "repository_visibility_not_public",
                    })
                    held_slots.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision,
                    })
                else:
                    missing.append({
                        "slot": cursor.isoformat(), "status": "UNVERIFIED_BILLING_GUARD_SKIP",
                        "scheduler_run_id": scheduler.get("id"),
                    })
            elif decision == "SKIPPED_GLOBAL_HOLD_ACTIVE":
                if record.get("global_hold_state") == "HOLD":
                    safe_skips.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision, "reason": "authoritative_global_hold_issue_open",
                    })
                    held_slots.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision,
                    })
                else:
                    missing.append({
                        "slot": cursor.isoformat(), "status": "UNVERIFIED_GLOBAL_HOLD_SKIP",
                        "scheduler_run_id": scheduler.get("id"),
                    })
            elif decision in {"SKIPPED_GLOBAL_HOLD_UNVERIFIED", "SKIPPED_GLOBAL_HOLD_UNREADABLE"}:
                missing.append({
                    "slot": cursor.isoformat(), "status": "GLOBAL_HOLD_UNVERIFIED",
                    "scheduler_run_id": scheduler.get("id"),
                })
            elif decision == "SKIPPED_RECENT_SCHEDULER_RUN":
                recent_id = str(record.get("recent_child_loop_run_id") or "")
                recent_run = next((
                    r for r in loops
                    if str(r.get("id", "")) == recent_id
                    and r.get("event") == "workflow_dispatch"
                    and "policy_dispatch=30m_scheduler" in (r.get("display_title") or r.get("name") or "")
                ), None)
                recent_created = parse_utc(recent_run.get("created_at")) if recent_run else None
                recorded_recent_created = parse_utc(record.get("recent_child_loop_created_at"))
                current_created = parse_utc(scheduler.get("created_at"))
                cooldown_valid = (
                    bool(recent_id) and recent_run is not None
                    and recent_created is not None and recorded_recent_created == recent_created
                    and current_created is not None
                    and timedelta(0) <= current_created - recent_created <= timedelta(minutes=25)
                    and recent_created < current_created
                )
                if cooldown_valid:
                    safe_skips.append({
                        "slot": cursor.isoformat(), "scheduler_run_id": scheduler.get("id"),
                        "decision": decision, "recent_child_loop_run_id": recent_id,
                    })
                else:
                    missing.append({
                        "slot": cursor.isoformat(), "status": "UNVERIFIED_RECENT_SCHEDULER_SKIP",
                        "scheduler_run_id": scheduler.get("id"),
                        "recent_child_loop_run_id": recent_id or None,
                    })
            else:
                missing.append({
                    "slot": cursor.isoformat(), "status": "UNSUPPORTED_DECISION",
                    "scheduler_run_id": scheduler.get("id"),
                })
        cursor -= timedelta(minutes=slot_interval_minutes)

    status = "BLOCKED" if missing else ("HOLD" if held_slots else ("PENDING" if pending else "PASS"))
    return {
        "status": status,
        "checked_slots": len(confirmed) + len(safe_skips) + len(missing) + len(pending),
        "confirmed_slots": confirmed,
        "safe_skips": safe_skips,
        "held_slots": held_slots,
        "missing_slots": missing,
        "pending_slots": pending,
        "grace_minutes": grace_minutes,
        "detail": f"{slot_interval_minutes}-minute scheduler slots verified against run-ID-bound decision artifacts; dispatch cooldown skips require a matching prior scheduler run within 25 minutes",
    }

def evaluate(
    runs_payload: Any,
    durable_payload: Any,
    *,
    run_id: str,
    head_sha: str,
    started_at: str,
    state_meta: Any = None,
    state_response: Any = None,
    schedule_evidence: bool = False,
    scheduler_decisions: Any = None,
    schedule_enabled: bool | None = True,
) -> dict[str, Any]:
    checks: dict[str, dict[str, Any]] = {}
    reasons: list[str] = []

    runs_payload = normalize_actions_runs(runs_payload)
    runs_shape_ok = (
        isinstance(runs_payload, dict)
        and isinstance(runs_payload.get("workflow_runs"), list)
        and all(isinstance(item, dict) for item in runs_payload["workflow_runs"])
    )
    runs_have_valid_workflow_ids = runs_shape_ok and all(
        type(item.get("workflow_id")) is int and item["workflow_id"] > 0
        for item in runs_payload["workflow_runs"]
    )
    runs_ok = runs_shape_ok and runs_have_valid_workflow_ids
    checks["actions_api"] = {
        "status": "PASS" if runs_ok else "BLOCKED",
        "detail": (
            "Recent workflow runs retrieved with valid workflow IDs"
            if runs_ok else "Actions evidence missing, malformed, or missing a valid workflow_id"
        ),
    }
    if not runs_ok:
        reasons.append("Actions API evidence unavailable or malformed (workflow_id validation failed)")

    state_ok = isinstance(durable_payload, dict)
    recovery = durable_payload.get("recovery_ai") if state_ok else None
    checkpoint = recovery.get("checkpoint") if isinstance(recovery, dict) else None
    checkpoint_ok = checkpoint is None or (
        isinstance(checkpoint, dict)
        and checkpoint.get("verified") is True
        and isinstance(checkpoint.get("task_id"), str)
        and bool(checkpoint.get("task_id"))
        and isinstance(checkpoint.get("checkpoint_id"), str)
        and bool(checkpoint.get("checkpoint_id"))
        and parse_utc(checkpoint.get("saved_at")) is not None
    )
    recovery_ok = (
        isinstance(recovery, dict)
        and type(recovery.get("schema_version")) is int
        and recovery.get("schema_version") == 1
        and isinstance(recovery.get("tasks"), dict)
        and "checkpoint" in recovery
        and checkpoint_ok
    )
    checks["durable_state"] = {
        "status": "PASS" if state_ok else "BLOCKED",
        "detail": "Durable loop state parsed" if state_ok else "Durable state missing or malformed",
    }
    checks["recovery_schema"] = {
        "status": "PASS" if recovery_ok else "BLOCKED",
        "detail": (
            "Recovery AI schema and optional checkpoint validated"
            if recovery_ok else "Recovery AI schema, task map, or checkpoint invalid"
        ),
    }
    if not state_ok or not recovery_ok:
        reasons.append("Durable Recovery AI evidence unavailable or invalid")

    started_dt = parse_utc(started_at)
    recovery_updated_at = (
        parse_utc(recovery.get("state_updated_at"))
        if isinstance(recovery, dict) else None
    )
    recovery_age_seconds = None
    recovery_freshness_errors: list[str] = []
    if recovery_updated_at is None:
        recovery_freshness_errors.append("Recovery AI state_updated_at missing or invalid")
    if started_dt is None:
        recovery_freshness_errors.append("monitor start timestamp missing or invalid")
    if recovery_updated_at is not None and started_dt is not None:
        recovery_age_seconds = int((started_dt - recovery_updated_at).total_seconds())
        if recovery_age_seconds < -MAX_FUTURE_CLOCK_SKEW_SECONDS:
            recovery_freshness_errors.append("Recovery AI update timestamp is too far in the future")
        elif recovery_age_seconds > MAX_STATE_AGE_HOURS * 3600:
            recovery_freshness_errors.append(
                f"Recovery AI state is older than {MAX_STATE_AGE_HOURS} hours"
            )
    recovery_freshness_ok = not recovery_freshness_errors
    checks["recovery_freshness"] = {
        "status": "PASS" if recovery_freshness_ok else "BLOCKED",
        "state_updated_at": recovery.get("state_updated_at") if isinstance(recovery, dict) else None,
        "age_seconds": recovery_age_seconds,
        "max_age_hours": MAX_STATE_AGE_HOURS,
        "detail": "Recovery AI document update timestamp is fresh"
                  if recovery_freshness_ok else "; ".join(recovery_freshness_errors),
    }
    if not recovery_freshness_ok:
        reasons.extend(recovery_freshness_errors)

    meta_ok = isinstance(state_meta, dict)
    branch_sha = state_meta.get("branch_tip_sha") if meta_ok else None
    commit_sha = state_meta.get("state_commit_sha") if meta_ok else None
    commit_time = parse_utc(state_meta.get("state_commit_timestamp")) if meta_ok else None
    response_blob_sha = state_response.get("sha") if isinstance(state_response, dict) else None
    calculated_blob_sha = github_blob_sha(state_response)
    declared_blob_sha = state_meta.get("contents_blob_sha") if meta_ok else None
    provenance_errors: list[str] = []

    if not isinstance(branch_sha, str) or not SHA_RE.fullmatch(branch_sha):
        provenance_errors.append("state branch tip SHA missing or invalid")
    if not isinstance(commit_sha, str) or not SHA_RE.fullmatch(commit_sha):
        provenance_errors.append("pinned state commit SHA missing or invalid")
    elif branch_sha != commit_sha:
        provenance_errors.append("state branch tip and pinned commit SHA differ")
    if commit_time is None:
        provenance_errors.append("state commit timestamp missing or invalid")
    if not isinstance(response_blob_sha, str) or not SHA_RE.fullmatch(response_blob_sha):
        provenance_errors.append("Contents API blob SHA missing or invalid")
    if declared_blob_sha != response_blob_sha:
        provenance_errors.append("declared and Contents API blob SHAs differ")
    if calculated_blob_sha is None or calculated_blob_sha != response_blob_sha:
        provenance_errors.append("Git blob SHA does not match downloaded state bytes")
    if started_dt is None:
        provenance_errors.append("monitor start timestamp missing or invalid")

    state_age_seconds = None
    if commit_time is not None and started_dt is not None:
        state_age_seconds = int((started_dt - commit_time).total_seconds())
        if state_age_seconds < -MAX_FUTURE_CLOCK_SKEW_SECONDS:
            provenance_errors.append("state commit timestamp is too far in the future")
        elif state_age_seconds > MAX_STATE_AGE_HOURS * 3600:
            provenance_errors.append(
                f"durable state is older than {MAX_STATE_AGE_HOURS} hours"
            )

    provenance_ok = not provenance_errors
    checks["state_provenance"] = {
        "status": "PASS" if provenance_ok else "BLOCKED",
        "branch_tip_sha": branch_sha if isinstance(branch_sha, str) else None,
        "state_commit_sha": commit_sha if isinstance(commit_sha, str) else None,
        "contents_blob_sha": response_blob_sha if isinstance(response_blob_sha, str) else None,
        "state_age_seconds": state_age_seconds,
        "max_state_age_hours": MAX_STATE_AGE_HOURS,
        "detail": "Pinned state source and Git blob integrity verified" if provenance_ok
                  else "; ".join(provenance_errors),
    }
    if not provenance_ok:
        reasons.extend(provenance_errors)

    held_ids: list[str] = []
    review_ids: list[str] = []
    malformed_ids: list[str] = []
    if recovery_ok:
        for task_id, record in recovery["tasks"].items():
            if not isinstance(record, dict):
                malformed_ids.append(str(task_id))
                continue
            if "held" in record and type(record["held"]) is not bool:
                malformed_ids.append(str(task_id))
            if "resume_requires_review" in record and type(record["resume_requires_review"]) is not bool:
                malformed_ids.append(str(task_id))
            if record.get("held") is True:
                held_ids.append(str(task_id))
            if record.get("resume_requires_review") is True:
                review_ids.append(str(task_id))
    if held_ids or review_ids or malformed_ids:
        checks["recovery_safety"] = {
            "status": "BLOCKED" if malformed_ids else "HOLD",
            "held_task_count": len(held_ids),
            "resume_review_required_count": len(review_ids),
            "malformed_task_record_count": len(set(malformed_ids)),
            "detail": "Held, review-pending, or malformed task records detected; no state was changed",
        }
        if malformed_ids:
            reasons.append("Malformed recovery task record detected")
        else:
            reasons.append("HOLD: held or pending-review tasks remain safely gated")
    elif recovery_ok:
        checks["recovery_safety"] = {
            "status": "PASS",
            "held_task_count": 0,
            "resume_review_required_count": 0,
            "malformed_task_record_count": 0,
            "detail": "No held or review-pending task flags detected",
        }
    else:
        checks["recovery_safety"] = {"status": "BLOCKED", "detail": "Cannot evaluate recovery safety"}

    if schedule_evidence:
        slot_report = evaluate_schedule_slots(
            runs_payload["workflow_runs"] if runs_ok else [],
            started_at,
            scheduler_decisions=scheduler_decisions,
            schedule_enabled=schedule_enabled,
        )
        checks["schedule_slot_coverage"] = slot_report
        if slot_report["status"] == "BLOCKED":
            reasons.append("Expected scheduler slot missing or scheduler decision evidence unverified")
        elif slot_report["status"] == "HOLD":
            reasons.append("HOLD: scheduler intentionally stopped by Global HOLD, kill switch, or billing guard")

    # Queue eligibility and independent human approval require separate, authoritative
    # evidence. This monitor does not infer approval from task catalog fields or labels.
    checks["queue_and_approval"] = {
        "status": "NOT_EVALUATED",
        "detail": "Queue eligibility and independent human approval require a separate authoritative gate; this monitor does not grant execution permission",
    }

    if runs_ok:
        active = [
            item for item in runs_payload["workflow_runs"]
            if item.get("workflow_id") == 369890295
            and item.get("status") in {"queued", "in_progress"}
        ]
        checks["main_loop_activity"] = {
            "status": "PASS" if active else "INFO",
            "outcome": "ACTIVE" if active else "NO_CHANGE",
            "workflow_id": 369890295,
            "active_run_count": len(active),
            "detail": (
                "Main LOOP workflow activity confirmed by fixed workflow ID; monitor did not dispatch or cancel anything"
                if active else "No active Main LOOP run observed for the fixed workflow ID; no dispatch was attempted"
            ),
        }
    else:
        checks["main_loop_activity"] = {
            "status": "BLOCKED",
            "outcome": "UNVERIFIED",
            "workflow_id": 369890295,
            "active_run_count": None,
            "detail": "Main LOOP activity cannot be verified because Actions run records or workflow IDs are invalid",
        }

    monitor_sha_ok = isinstance(head_sha, str) and bool(SHA_RE.fullmatch(head_sha))
    if not monitor_sha_ok:
        reasons.append("Monitor source HEAD SHA missing or invalid")
    checks["monitor_source"] = {
        "status": "PASS" if monitor_sha_ok else "BLOCKED",
        "detail": "Monitor source HEAD SHA recorded" if monitor_sha_ok else "Monitor source HEAD SHA missing or invalid",
    }

    only_deliberate_hold = bool(reasons) and all(
        reason.startswith("HOLD:") for reason in reasons
    )
    status = "HOLD" if only_deliberate_hold else ("BLOCKED" if reasons else "PASS")
    return {
        "schema_version": 2,
        "run_id": str(run_id),
        "monitor_head_sha": head_sha if monitor_sha_ok else None,
        "state_branch_tip_sha": branch_sha if isinstance(branch_sha, str) else None,
        "state_commit_sha": commit_sha if isinstance(commit_sha, str) else None,
        "state_blob_sha": response_blob_sha if isinstance(response_blob_sha, str) else None,
        "state_age_seconds": state_age_seconds,
        "recovery_state_updated_at": recovery.get("state_updated_at") if isinstance(recovery, dict) else None,
        "recovery_state_age_seconds": recovery_age_seconds,
        "scheduled_at": None,
        "schedule_expression": (
            "17,47 * * * * (UTC)" if schedule_enabled is True
            else "PAUSED_PENDING_STRICT_SINGLE_WORKER_PROOF" if schedule_enabled is False
            else "UNKNOWN_BLOCKED"
        ),
        "started_at": started_at,
        "completed_at": utc_now(),
        "status": status,
        "dispatch_allowed": False,
        "checks": checks,
        "failure_reason": "; ".join(dict.fromkeys(reasons)) or None,
        "limitations": [
            "PASS and HOLD are health/control outcomes only and never authorize task execution.",
            "HOLD is distinct from system failure only when all evidence/provenance checks pass and no malformed records are present.",
            "Queue eligibility and independent human approval are not evaluated by this health monitor and must be enforced by a separate execution gate.",
            "The 24-hour state-age ceiling is a conservative monitoring guard, not a verified normal writer cadence.",
            "Recovery AI state freshness is measured from its own state_updated_at field, separately from the outer Git commit timestamp.",
            "GitHub scheduled events may be delayed or skipped; this report does not imply a missed run succeeded.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs-json", required=True)
    parser.add_argument("--state-json", required=True)
    parser.add_argument("--state-meta-json", required=True)
    parser.add_argument("--scheduler-decisions-json", required=False)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    started = utc_now()
    runs = load_json(args.runs_json)
    state_response = load_json(args.state_json)
    state_meta = load_json(args.state_meta_json)
    scheduler_decisions = load_json(args.scheduler_decisions_json) if args.scheduler_decisions_json else None
    state = decode_github_contents(state_response)
    scheduler_workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "distributed-loop-v3-30m-scheduler.yml"
    )
    try:
        scheduler_text = scheduler_workflow.read_text(encoding="utf-8")
        event_block = scheduler_text.split("\\non:", 1)[1].split("\\npermissions:", 1)[0]
        schedule_enabled = "schedule:" in event_block
    except (OSError, IndexError):
        schedule_enabled = None
    report = evaluate(
        runs, state,
        run_id=os.environ.get("GITHUB_RUN_ID", "unknown"),
        head_sha=os.environ.get("GITHUB_SHA", ""),
        started_at=started,
        state_meta=state_meta,
        state_response=state_response,
        schedule_evidence=True,
        scheduler_decisions=scheduler_decisions,
        schedule_enabled=schedule_enabled,
    )
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": report["status"], "dispatch_allowed": False,
                      "failure_reason": report["failure_reason"]}, ensure_ascii=False))
    # A BLOCKED report is still written and uploaded by the workflow's
    # always()-guarded summary/artifact steps, but the run must be visibly red.
    # Only a complete health PASS may produce a successful Actions conclusion.
    return 0 if report["status"] in {"PASS", "HOLD"} else 1


if __name__ == "__main__":
    raise SystemExit(main())

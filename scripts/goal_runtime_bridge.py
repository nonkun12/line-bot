"""Connect goal planning to the existing guarded autonomous runtime."""
from __future__ import annotations
import argparse, hashlib, json, os, re, subprocess, sys, tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from scripts.autonomous_task_refill import read_json, _validate_task
from scripts.goal_autopilot import evaluate_goal
from scripts.goal_state_store import GoalStateStore
from core.loop_failure_codes import extract_safe_failure_code, is_safe_failure_code

ROOT = Path(__file__).resolve().parents[1]
GOAL_ID = "distributed-loop-main-goal-v1"

def _write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)

def _authorized_queue(queue_path: Path, catalog_path: Path, completed: set[str]) -> list[dict[str, Any]]:
    queue, catalog = read_json(queue_path), read_json(catalog_path)
    queued, registered = queue.get("tasks"), catalog.get("tasks")
    if not isinstance(queued, list) or not isinstance(registered, list):
        raise ValueError("queue_or_catalog_tasks_invalid")
    by_id = {}
    for raw in registered:
        task = _validate_task(raw)
        if task["id"] in by_id:
            raise ValueError("duplicate_registered_task_id")
        if isinstance(raw.get("recovery_parent_task_id"), str):
            task["recovery_parent_task_id"] = raw["recovery_parent_task_id"]
        by_id[task["id"]] = task
    result, seen = [], set()
    for raw in queued:
        if not isinstance(raw, dict):
            raise ValueError("runtime_task_invalid")
        task_id = raw.get("id")
        if not isinstance(task_id, str) or task_id in seen:
            raise ValueError("runtime_task_id_invalid_or_duplicate")
        seen.add(task_id)
        trusted = by_id.get(task_id)
        if trusted is None or trusted.get("execution_approved") is not True:
            raise ValueError("runtime_task_not_explicitly_approved")
        if any(raw.get(k) != trusted.get(k) for k in ("id", "instruction", "allowed_paths")):
            raise ValueError("runtime_task_definition_mismatch")
        if task_id in completed:
            continue
        kind = "TEST" if all(p.startswith(("tests/", "uhip/tests/")) for p in trusted["allowed_paths"]) else "CODE_CHANGE"
        selected = {
            "task_id": task_id, "instruction": trusted["instruction"], "status": "PENDING",
            "kind": kind, "execution_authorized": True, "allowed_paths": list(trusted["allowed_paths"]),
            "priority": 0,
        }
        if isinstance(trusted.get("recovery_parent_task_id"), str):
            selected["recovery_parent_task_id"] = trusted["recovery_parent_task_id"]
        if isinstance(raw.get("approval"), dict):
            selected["approval"] = raw["approval"]
        result.append(selected)
    return result

def _load_goal(store: GoalStateStore, state: dict[str, Any], tasks: list[dict[str, Any]], completed: set[str], resume_task_id: str = ""):
    """Build a run-scoped goal without mutating unrelated durable HOLD state.

    Global safety controls and unresolved in-flight work remain authoritative.
    Existing HELD/FAILED tasks stay held; they only block a candidate with the
    same ID. The transient goal is never written back as the durable main goal.
    """
    existing = state.get("goal_autopilot")
    if existing is None:
        safety_gate, kill_switch = True, False
        existing_by_id = {}
    else:
        if not isinstance(existing, dict) or existing.get("goal_id") != GOAL_ID:
            raise ValueError("durable_goal_state_invalid")
        if evaluate_goal(existing)["decision"] == "INVALID":
            raise ValueError("durable_goal_state_invalid")
        safety_gate = existing.get("safety_gate")
        kill_switch = existing.get("kill_switch")
        existing_tasks = existing.get("tasks", [])
        if not isinstance(existing_tasks, list):
            raise ValueError("durable_goal_tasks_invalid")
        existing_by_id = {
            item.get("task_id"): item for item in existing_tasks
            if isinstance(item, dict) and isinstance(item.get("task_id"), str)
        }
        if any(item.get("status") == "IN_PROGRESS" for item in existing_tasks if isinstance(item, dict)):
            raise ValueError("in_flight_task_requires_reconciliation")
        completed_goal_ids = {
            item["task_id"] for item in existing_tasks
            if isinstance(item, dict) and item.get("status") == "COMPLETED"
        }
        if not completed_goal_ids.issubset(completed):
            raise ValueError("completed_goal_task_missing_durable_completion")
    if safety_gate is not True or kill_switch is not False:
        raise ValueError("global_goal_safety_gate_blocked")
    current_ids = {task["task_id"] for task in tasks}
    if resume_task_id and resume_task_id not in current_ids:
        raise ValueError("resume_task_not_in_current_approved_queue")
    scoped_tasks = []
    for task in tasks:
        prior = existing_by_id.get(task["task_id"])
        if prior is not None and prior.get("status") in {"HELD", "FAILED"}:
            if resume_task_id != task["task_id"]:
                raise ValueError("candidate_task_requires_human_review")
            task = dict(task)
            task["priority"] = max(
                (int(item.get("priority", 0)) for item in existing_by_id.values()
                 if type(item.get("priority", 0)) is int), default=0
            ) + 1
        if prior is not None and prior.get("status") == "IN_PROGRESS":
            raise ValueError("candidate_task_in_flight_requires_reconciliation")
        scoped_tasks.append(task)
    if not scoped_tasks:
        raise LookupError("no_authorized_tasks")
    goal = {
        "goal_id": GOAL_ID,
        "objective": "Execute only the current explicitly approved bounded runtime queue",
        "acceptance_criteria": [{"id": "approved-runtime-queue-complete", "verified": False}],
        "safety_gate": safety_gate, "kill_switch": kill_switch, "tasks": scoped_tasks,
    }
    store.create(goal)
    return store.read(GOAL_ID)

def _valid_success(row: dict[str, Any], task_id: str) -> bool:
    if row.get("task_id") != task_id or row.get("status") not in {"PASS", "NO_CHANGE"} or row.get("exit_code") != 0:
        return False
    for key in ("base_sha", "produced_sha"):
        value = row.get(key)
        if not isinstance(value, str) or len(value) != 40 or any(c not in "0123456789abcdef" for c in value):
            return False
    if not isinstance(row.get("run_nonce"), str) or not row["run_nonce"].strip():
        return False
    recovery = row.get("recovery_ai")
    tower = row.get("control_tower")
    orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
    rea_artifact = row.get("rea_artifact")
    if not isinstance(recovery, dict) or recovery.get("recorded") is not True:
        return False
    if not isinstance(orchestration, dict):
        return False
    if row.get("status") == "PASS":
        if orchestration.get("allow_continue") is not True:
            return False
    elif not (
        orchestration.get("phase") == "REPORT"
        and orchestration.get("next_action") == "REPORT_NO_CHANGE"
        and orchestration.get("reason_code") == "verified_no_change"
        and orchestration.get("allow_continue") is False
        and row.get("produced_sha") == row.get("base_sha")
    ):
        return False
    if not isinstance(rea_artifact, dict) or rea_artifact.get("status") not in {"PASS", "NO_CHANGE"}:
        return False
    try:
        from scripts.rea_control_tower_adapter import publish_row_has_valid_gates
        return publish_row_has_valid_gates(row, expected_sha=row["base_sha"]) is True
    except Exception:
        return False

def _append_blocked(path: Path, task_id: str, reason: str, *, rea: dict[str, Any] | None = None) -> None:
    row = {"timestamp": datetime.now(timezone.utc).isoformat(), "task_id": task_id,
           "status": "BLOCKED", "exit_code": 80, "failure_reason": reason}
    if isinstance(rea, dict):
        row["rea_preflight"] = rea
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

def _record_preflight_rea(path: Path, expected_sha: str, *, root: Path = ROOT) -> dict[str, Any]:
    """Persist bounded, read-only REA evidence before GoalAutopilot can return HOLD."""
    valid_sha = (
        isinstance(expected_sha, str)
        and len(expected_sha) == 40
        and all(char in "0123456789abcdef" for char in expected_sha)
    )
    evidence: dict[str, Any]
    try:
        from scripts.rea_control_tower_adapter import prepare_rea_evidence

        evidence = prepare_rea_evidence(root, expected_sha=expected_sha)
        if not isinstance(evidence, dict):
            evidence = {"gate": "BLOCKED", "reason_code": "rea_report_invalid"}
    except Exception:
        # Do not leak exception text, filesystem paths, or environment details.
        evidence = {"gate": "BLOCKED", "reason_code": "rea_preflight_failed"}

    gate = evidence.get("gate")
    if (
        gate not in {"PASS", "BLOCKED"}
        or not valid_sha
        or (gate == "PASS" and evidence.get("target_sha") != expected_sha)
    ):
        gate = "BLOCKED"
    reason = evidence.get("reason_code")
    if not isinstance(reason, str) or not reason or len(reason) > 80 or not reason.replace("_", "").isalnum():
        reason = "rea_preflight_blocked" if gate == "BLOCKED" else None
    scanner_status = evidence.get("scanner_status")
    scanner_status_valid = scanner_status in {"PASS", "FINDINGS"}
    if not scanner_status_valid:
        scanner_status = "BLOCKED"
    finding_count = evidence.get("finding_count")
    blocking_count = evidence.get("blocking_count")
    counts_valid = (
        type(finding_count) is int and 0 <= finding_count <= 10000
        and type(blocking_count) is int and 0 <= blocking_count <= 10000
        and blocking_count <= finding_count
    )
    if not counts_valid:
        finding_count = 0
        blocking_count = 0
    if (
        not scanner_status_valid
        or not counts_valid
        or (scanner_status == "PASS" and finding_count != 0)
        or (scanner_status == "FINDINGS" and finding_count == 0)
        or blocking_count
    ):
        gate = "BLOCKED"
    row = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": "pre_execution",
        "target_sha": expected_sha if valid_sha else None,
        "gate": gate,
        "reason_code": reason if gate == "BLOCKED" else None,
        "scanner_status": scanner_status,
        "finding_count": finding_count,
        "blocking_count": blocking_count,
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    canonical = json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    row["evidence_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
        print(f"REA_PREFLIGHT={gate} reason={row['reason_code'] or 'none'}", flush=True)
    except Exception:
        # Evidence that cannot be durably recorded must never permit execution.
        row["gate"] = "BLOCKED"
        row["reason_code"] = "rea_preflight_record_failed"
        row["scanner_status"] = "BLOCKED"
        canonical = json.dumps(
            {key: value for key, value in row.items() if key != "evidence_sha256"},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        row["evidence_sha256"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        print("REA_PREFLIGHT=BLOCKED reason=rea_preflight_record_failed", flush=True)
    return row


def _valid_no_execution_block(row: dict[str, Any] | None, task_id: str, child_returncode: int) -> bool:
    """Accept only an identity-bound guarded gate denial."""
    if not isinstance(row, dict) or child_returncode not in {81, 82, 83}:
        return False
    evidence = row.get("gate_evidence")
    expected_gate = {81: "execution_approval", 82: "emergency_stop", 83: "model_provider"}[child_returncode]
    expected_failure_reason = (
        "model_provider_gate:" + str(evidence.get("reason_code", ""))
        if child_returncode == 83 and isinstance(evidence, dict)
        else "guarded_runtime_gate:" + expected_gate + ":" + str(evidence.get("reason_code", ""))
        if isinstance(evidence, dict)
        else ""
    )
    base_sha, produced_sha, nonce = row.get("base_sha"), row.get("produced_sha"), row.get("run_nonce")
    return bool(
        row.get("task_id") == task_id and row.get("status") == "BLOCKED"
        and row.get("exit_code") == child_returncode
        and isinstance(base_sha, str) and len(base_sha) == 40
        and all(ch in "0123456789abcdef" for ch in base_sha)
        and produced_sha == base_sha
        and isinstance(nonce, str) and len(nonce) == 32
        and all(ch in "0123456789abcdef" for ch in nonce)
        and isinstance(evidence, dict) and evidence.get("gate") == "BLOCKED"
        and evidence.get("gate_name") == expected_gate
        and evidence.get("exit_code") == child_returncode
        and isinstance(evidence.get("reason_code"), str) and bool(evidence.get("reason_code").strip())
        and row.get("failure_reason") == expected_failure_reason
        and (
            child_returncode != 83
            or evidence.get("reason_code") in {
                "local_adapter_unavailable", "isolated_model_broker_unavailable",
            }
        )
        and all(evidence.get(key) is False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
        ))
    )



def _child_halt_marker(returncode: int) -> str | None:
    """Return a fixed, secret-free Actions log marker for abnormal child exits."""
    if type(returncode) is not int:
        raise TypeError("child_returncode_must_be_int")
    if returncode == 0:
        return None
    return "MINIMAL_LOOP:HALT reason=child_runner_nonzero_exit exit_code=" + str(returncode)


def _select_task_result(rows: list[dict[str, Any]], task_id: str) -> dict[str, Any] | None:
    """Accept exactly one well-formed row, bound to the claimed task identity."""
    if len(rows) != 1:
        return None
    row = rows[0]
    return row if isinstance(row, dict) and row.get("task_id") == task_id else None


def _failure_evidence(child_returncode: int, row: dict[str, Any] | None) -> dict[str, Any]:
    """Persist only bounded, allowlisted failure metadata; never copy raw logs."""
    if row is None:
        if child_returncode in {78, 79}:
            return {
                "stage": "child_runner",
                "reason_code": "guarded_runner_sentinel",
                "child_exit_code": child_returncode,
            }
        return {
            "stage": "result_collection",
            "reason_code": "result_missing_or_ambiguous",
            "child_exit_code": child_returncode,
        }
    row_status = row.get("status")
    safe_status = row_status if isinstance(row_status, str) and row_status in {
        "PASS", "NO_CHANGE", "FAIL", "BLOCKED", "NOT_RUN", "INCOMPLETE"
    } else "NOT_RUN"
    result: dict[str, Any] = {
        "child_exit_code": child_returncode,
        "result_status": safe_status,
    }
    row_exit = row.get("exit_code")
    if type(row_exit) is int and -255 <= row_exit <= 255:
        result["result_exit_code"] = row_exit
    if child_returncode in {78, 79}:
        result.update(stage="child_runner", reason_code="guarded_runner_sentinel")
    elif child_returncode != 0:
        result.update(stage="child_runner", reason_code="runner_nonzero_exit")
    else:
        result.update(stage="independent_evidence", reason_code="success_evidence_rejected")
    raw_failure = row.get("failure_code") or row.get("failure_reason")
    if isinstance(raw_failure, str):
        safe_code = extract_safe_failure_code(raw_failure)
        if safe_code and is_safe_failure_code(safe_code):
            result["failure_code"] = safe_code
    return result


def _safe_runtime_diagnostic(stdout_path: Path, stderr_path: Path, exit_code: int) -> dict[str, Any]:
    """Return bounded diagnostic metadata without archiving arbitrary child output."""
    if type(exit_code) is not int or not -255 <= exit_code <= 255:
        raise ValueError("runtime_diagnostic_exit_code_invalid")

    def _read_tail(path: Path) -> str:
        try:
            with path.open("rb") as handle:
                handle.seek(max(0, path.stat().st_size - 65536))
                return handle.read().decode("utf-8", errors="replace")
        except OSError:
            return ""

    stdout_markers: list[dict[str, str]] = []
    marker_patterns = (
        re.compile(r"^GOAL_AUTOPILOT=(PASS|BLOCKED) reason=([a-z0-9_]{1,80})$"),
        re.compile(r"^REA_PREFLIGHT=(PASS|BLOCKED) reason=([a-z0-9_]{1,80})$"),
        re.compile(r"^MINIMAL_LOOP:HALT reason=([a-z0-9_]{1,80}) exit_code=([0-9]{1,3})$"),
    )
    for line in _read_tail(stdout_path).splitlines()[-200:]:
        candidate = line.strip()
        for pattern in marker_patterns:
            match = pattern.fullmatch(candidate)
            if match:
                stdout_markers.append({"marker": pattern.pattern.split("=")[0], "values": "|".join(match.groups())})
                break

    frames: list[dict[str, Any]] = []
    exception_type = None
    frame_pattern = re.compile(r'^\\s*File "([^"]+)", line ([0-9]{1,7}), in ([A-Za-z0-9_< >.-]{1,100})    """Persist bounded pre-execution HOLD evidence for REA; never changes authorization."""
    raw_tasks = goal.get("tasks", [])
    tasks = raw_tasks if isinstance(raw_tasks, list) else []
    counts: dict[str, int] = {}
    blocked_tasks: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        status = task.get("status")
        if isinstance(status, str):
            counts[status] = counts.get(status, 0) + 1
        if status not in {"HELD", "FAILED", "IN_PROGRESS"}:
            continue
        item: dict[str, Any] = {}
        for key in ("task_id", "status"):
            value = task.get(key)
            if isinstance(value, str) and value:
                item[key] = value[:120]
        reason = task.get("hold_reason")
        if isinstance(reason, str) and reason and len(reason) <= 100 and reason.replace("_", "").replace("-", "").isalnum():
            item["hold_reason"] = reason
        evidence = task.get("failure_evidence")
        if isinstance(evidence, dict):
            safe_evidence: dict[str, Any] = {}
            for key in ("stage", "reason_code", "result_status", "failure_code"):
                value = evidence.get(key)
                if isinstance(value, str) and len(value) <= 80 and value.replace("_", "").replace("-", "").isalnum():
                    safe_evidence[key] = value
            for key in ("child_exit_code", "result_exit_code"):
                value = evidence.get(key)
                if type(value) is int and -255 <= value <= 255:
                    safe_evidence[key] = value
            if safe_evidence:
                item["failure_evidence"] = safe_evidence
        if item:
            blocked_tasks.append(item)
    reason = decision.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "failed_or_held_task_requires_review" if blocked_tasks else "unclassified_goal_decision"
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": "pre_execution",
        "decision": decision.get("decision") if decision.get("decision") in {"HOLD", "INVALID", "COMPLETE"} else "HOLD",
        "reason": reason if isinstance(reason, str) and len(reason) <= 100 and reason.replace("_", "").replace("-", "").isalnum() else "unclassified_goal_decision",
        "task_id": decision.get("task_id") if isinstance(decision.get("task_id"), str) else None,
        "task_ids": decision.get("task_ids") if isinstance(decision.get("task_ids"), list) and all(isinstance(x, str) for x in decision["task_ids"]) else [],
        "task_counts": counts,
        "blocked_tasks": blocked_tasks[:50],
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _reconcile_claimed_tasks(store: GoalStateStore, task_ids: set[str], output: Path,
                            failed_task_id: str | None = None) -> None:
    if not task_ids:
        return
    loaded = store.read(GOAL_ID)
    if loaded is None:
        raise RuntimeError("goal_state_missing_while_reconciling")
    revision, goal = loaded
    for task in goal["tasks"]:
        if task["task_id"] in task_ids:
            task.pop("completion_evidence", None)
            if task["task_id"] == failed_task_id:
                task["status"] = "HELD"
                task["hold_reason"] = "guarded_runtime_or_evidence_gate_failed"
            else:
                # Earlier tasks in this un-published workflow are not complete
                # in durable state; leave them pending for a later safe cycle.
                task["status"] = "PENDING"
                task.pop("hold_reason", None)
    for criterion in goal["acceptance_criteria"]:
        criterion["verified"] = False
        criterion.pop("evidence_ref", None)
    store.compare_and_swap(GOAL_ID, revision, goal)
    latest = store.read(GOAL_ID)
    if latest is None:
        raise RuntimeError("goal_state_missing_after_reconciliation")
    _write_state(output, latest[1])


def run(args: argparse.Namespace) -> int:
    root = Path(getattr(args, "root", ROOT)).resolve()
    if not root.is_dir():
        raise ValueError("goal_runtime_root_unavailable")
    queue_path = Path(getattr(args, "task_queue", None) or os.environ.get("AUTONOMOUS_LOOP_TASK_QUEUE", ".github/autonomous-loop-tasks.json"))
    state_path, results_path, stop_file = args.state.resolve(), args.results.resolve(), args.stop_file.resolve()
    goal_output = args.goal_state_output.resolve()
    goal_output.unlink(missing_ok=True)
    state = read_json(state_path)
    done = state.get("completed", [])
    if not isinstance(done, list) or not all(isinstance(x, str) for x in done):
        raise ValueError("durable_completed_state_invalid")
    completed = set(done)
    rea_path = Path(os.environ.get(
        "REA_PREFLIGHT_EVIDENCE_PATH",
        str(results_path.with_name("rea-preflight-evaluations.jsonl")),
    ))
    rea_preflight = _record_preflight_rea(rea_path, os.environ.get("GITHUB_SHA", ""), root=root)
    queue_data = read_json(queue_path)
    raw_queue_tasks = queue_data.get("tasks")
    if not isinstance(raw_queue_tasks, list):
        raise ValueError("runtime_queue_tasks_invalid")
    catalog_data = read_json(args.catalog)
    raw_catalog_tasks = catalog_data.get("tasks")
    if not isinstance(raw_catalog_tasks, list):
        raise ValueError("runtime_catalog_tasks_invalid")
    # Keep the exact selected task identity visible across the refill -> Goal bridge
    # boundary. A silent exit-78 made a populated queue indistinguishable from an
    # empty queue, so emit bounded counts and a reason without exposing instructions.
    authorized = _authorized_queue(queue_path, args.catalog, completed)
    # Independently re-check Recovery AI at the Goal bridge boundary. A
    # GOAL_RESUME_TASK_ID only acknowledges the Goal-layer review; it must never
    # bypass a Recovery AI HOLD or a pending post-resume review.
    try:
        from scripts.recovery_ai import RecoveryStore
        recovery_store = RecoveryStore(state_path.parent / "recovery-ai-state.json")
        recovery_store.ensure_initialized()
        blocked_recovery_ids = []
        for candidate in authorized:
            recovery_status = recovery_store.task_hold_status(candidate["task_id"])
            if recovery_status.get("state") != "CLEAR":
                blocked_recovery_ids.append(candidate["task_id"])
    except Exception:
        _append_blocked(
            results_path,
            authorized[0]["task_id"],
            "goal_bridge_recovery_state_unavailable_or_invalid",
        )
        print("GOAL_AUTOPILOT=BLOCKED reason=recovery_state_unavailable_or_invalid", flush=True)
        return 80
    if blocked_recovery_ids:
        _append_blocked(
            results_path,
            blocked_recovery_ids[0],
            "goal_bridge_recovery_hold_requires_explicit_review",
        )
        print(
            "GOAL_AUTOPILOT=BLOCKED reason=recovery_hold_requires_explicit_review "
            f"blocked_count={len(blocked_recovery_ids)}",
            flush=True,
        )
        return 80

    if not authorized:
        queued_ids = {item.get("id") for item in raw_queue_tasks if isinstance(item, dict)}
        catalog_ids = {item.get("id") for item in raw_catalog_tasks if isinstance(item, dict)}
        print(
            "GOAL_AUTOPILOT=BLOCKED reason=no_authorized_tasks "
            f"queue_count={len(raw_queue_tasks)} "
            f"catalog_count={len(raw_catalog_tasks)} "
            f"queue_completed_matches={len(queued_ids.intersection(completed))} "
            f"queue_catalog_matches={len(queued_ids.intersection(catalog_ids))}",
            flush=True,
        )
        goal_state = state.get("goal_autopilot")
        goal_tasks = goal_state.get("tasks") if isinstance(goal_state, dict) else None
        if isinstance(goal_tasks, list) and any(
            isinstance(task, dict) and task.get("status") == "IN_PROGRESS"
            for task in goal_tasks
        ):
            print(
                "GOAL_AUTOPILOT=BLOCKED reason=in_flight_task_requires_reconciliation",
                flush=True,
            )
            return 80
        return 78
    if rea_preflight.get("gate") != "PASS":
        reason = rea_preflight.get("reason_code")
        if not isinstance(reason, str) or not reason:
            reason = "rea_preflight_blocked"
        _append_blocked(
            results_path,
            authorized[0]["task_id"],
            "control_tower_rea:" + reason,
            rea=rea_preflight,
        )
        print("GOAL_AUTOPILOT=BLOCKED reason=rea_preflight_" + reason, flush=True)
        return 0
    with tempfile.TemporaryDirectory(prefix="goal-autopilot-") as tmp:
        store = GoalStateStore(Path(tmp) / "goal.sqlite3")
        claimed_this_run: set[str] = set()
        loaded = _load_goal(store, state, authorized, completed, os.environ.get("GOAL_RESUME_TASK_ID", "").strip())
        if loaded is None:
            raise RuntimeError("goal_state_missing")
        _, goal = loaded
        for _ in range(args.max_tasks):
            if stop_file.exists():
                if claimed_this_run:
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return 80
                return 79
            claim = store.claim_next(GOAL_ID)
            if claim.get("decision") == "COMPLETE":
                break
            if claim.get("decision") != "CLAIMED":
                diagnostics_path = Path(os.environ.get(
                    "GOAL_AUTOPILOT_DIAGNOSTICS_PATH",
                    str(goal_output.with_name("goal-autopilot-hold-evaluations.jsonl")),
                ))
                _append_hold_diagnostic(diagnostics_path, claim, goal)
                if claimed_this_run:
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return 80
                return 79
            claimed_this_run.add(str(claim["task_id"]))
            loaded = store.read(GOAL_ID)
            if loaded is None:
                raise RuntimeError("goal_state_disappeared_after_claim")
            _, claimed_goal = loaded
            selected = next(t for t in authorized if t["task_id"] == claim["task_id"])
            one_task = {
                "id": selected["task_id"], "instruction": selected["instruction"],
                "allowed_paths": selected["allowed_paths"], "execution_approved": True,
            }
            if "recovery_parent_task_id" in selected:
                one_task["recovery_parent_task_id"] = selected["recovery_parent_task_id"]
            if "approval" in selected:
                one_task["approval"] = selected["approval"]
            one_queue = {"version": 1, "max_tasks_per_run": 1, "tasks": [one_task]}
            with tempfile.TemporaryDirectory(prefix="goal-runtime-queue-") as queue_tmp:
                child_queue = Path(queue_tmp) / "queue.json"
                child_queue.write_text(json.dumps(one_queue, ensure_ascii=False) + "\n", encoding="utf-8")
                env = os.environ.copy()
                # The trusted guard needs one short-lived GitHub token for
                # shared STOP and one-time approval checks. Normalize it to one
                # variable; run_guarded_runtime removes it before task execution.
                # Never pass the signing private key beyond this process.
                github_token = (env.get("GITHUB_TOKEN") or env.get("GH_TOKEN") or "").strip()
                env.pop("GH_TOKEN", None)
                if github_token:
                    env["GITHUB_TOKEN"] = github_token
                else:
                    env.pop("GITHUB_TOKEN", None)
                env.pop("ORCA_APPROVAL_PRIVATE_KEY_PEM", None)
                # Resume identity is orchestration-only. Do not leak it into the
                # child runtime or its pytest suite, where it can alter unrelated
                # Goal bridge tests and task selection.
                env.pop("GOAL_RESUME_TASK_ID", None)
                env["AUTONOMOUS_LOOP_TASK_QUEUE"] = str(child_queue)
                env["AUTONOMOUS_LOOP_TASK_CATALOG"] = str(Path(args.catalog).resolve())
                if "recovery_parent_task_id" in selected:
                    env["ORCA_RECOVERY_CHILD_ADMISSION"] = "true"
                if isinstance(selected.get("approval"), dict):
                    env["AUTONOMOUS_RUN_SOURCE"] = "distributed-loop"
                    env["ORCA_SIGNED_TASK_APPROVAL_JSON"] = json.dumps(
                        selected["approval"], ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"),
                    )
                before = len(results_path.read_text(encoding="utf-8").splitlines()) if results_path.exists() else 0
                command = [sys.executable, "scripts/run_minimal_autonomous_loop.py",
                           "--max-tasks", "1", "--stop-file", str(stop_file),
                           "--state", str(state_path), "--results", str(results_path)]
                stdout_path, stderr_path = Path(queue_tmp) / "child.stdout", Path(queue_tmp) / "child.stderr"
                with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
                    child = subprocess.run(
                        command, cwd=root, env=env, check=False,
                        stdout=stdout_file, stderr=stderr_file,
                    )
                # Actions log consumers need an explicit, bounded HALT signal.
                # Never echo arbitrary child output here: it may contain secrets
                # or task-controlled text. Emit only a fixed reason code.
                halt_marker = _child_halt_marker(child.returncode)
                if halt_marker is not None:
                    print(halt_marker, flush=True)
                diagnostic_path = getattr(args, "runtime_diagnostic_output", None)
                if diagnostic_path:
                    diagnostic = _safe_runtime_diagnostic(
                        stdout_path, stderr_path, child.returncode
                    )
                    target = Path(diagnostic_path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(
                        json.dumps(diagnostic, ensure_ascii=False, sort_keys=True) + "\n",
                        encoding="utf-8",
                    )
            lines = results_path.read_text(encoding="utf-8").splitlines() if results_path.exists() else []
            rows = []
            result_lines_valid = True
            for line in lines[before:]:
                try:
                    value = json.loads(line)
                except (TypeError, ValueError):
                    result_lines_valid = False
                    break
                if not isinstance(value, dict):
                    result_lines_valid = False
                    break
                rows.append(value)
            row = _select_task_result(rows, selected["task_id"]) if result_lines_valid else None
            if (
                row is not None
                and child.returncode == 0
                and row.get("finalization_state") == "PROVISIONAL"
                and row.get("status") == "BLOCKED"
                and row.get("task_id") == selected["task_id"]
            ):
                # A provisional REA candidate is not a completed Goal task.
                # Return the run-local claim to PENDING while the workflow
                # performs the exact verifier handoff and guarded finalization.
                _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                return 0
            if (
                row is not None
                and child.returncode == 0
                and row.get("status") == "NO_CHANGE"
                and _valid_success(row, selected["task_id"])
            ):
                # NO_CHANGE is a clean terminal observation: keep the approved
                # task pending, do not count completion, and do not continue.
                _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                return 0
            if row is not None and child.returncode == 0 and _valid_success(row, selected["task_id"]):
                digest = hashlib.sha1(json.dumps(row, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                store.record_result(GOAL_ID, selected["task_id"], status="COMPLETED",
                    completion_evidence={"task_id": selected["task_id"], "verified": True,
                        "evidence_sha": digest, "verification_ref": "run:" + row["run_nonce"],
                        "completed_at": datetime.now(timezone.utc).isoformat()})
                completed.add(selected["task_id"])
                state["completed"] = sorted(completed)
                latest = store.read(GOAL_ID)
                assert latest is not None
                rev, updated = latest
                if all(t["status"] == "COMPLETED" for t in updated["tasks"]):
                    criterion = updated["acceptance_criteria"][0]
                    criterion["verified"] = True
                    criterion["evidence_ref"] = "commit:" + row["produced_sha"]
                    store.compare_and_swap(GOAL_ID, rev, updated)
                _write_state(state_path, state)
                if child.returncode != 0:
                    return child.returncode
            else:
                # Runner sentinels 78/79 mean the guarded child did not execute
                # this task (queue exhaustion or an upstream HOLD/STOP gate).
                # Preserve the sentinel and return the claim to PENDING: marking
                # it HELD here would create a second, stale GoalAutopilot hold
                # that survives after the upstream gate is independently reviewed.
                # This does not clear or bypass Recovery AI / STOP / approval gates.
                if child.returncode in {78, 79}:
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return child.returncode
                if _valid_no_execution_block(row, selected["task_id"], child.returncode):
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return 0
                failure_evidence = _failure_evidence(child.returncode, row)
                store.record_result(
                    GOAL_ID, selected["task_id"], status="HELD",
                    failure_evidence=failure_evidence,
                )
                _reconcile_claimed_tasks(store, claimed_this_run, goal_output, selected["task_id"])
                if row is None:
                    _append_blocked(results_path, selected["task_id"], "goal_runtime_result_missing_or_ambiguous")
                elif child.returncode == 0:
                    _append_blocked(results_path, selected["task_id"], "goal_runtime_independent_evidence_gate_failed")
                return child.returncode or 80
        latest = store.read(GOAL_ID)
        if latest:
            _write_state(goal_output, latest[1])
    return 0

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--stop-file", type=Path, required=True)
    parser.add_argument("--goal-state-output", type=Path, required=True)
    parser.add_argument("--max-tasks", type=int, default=1)
    parser.add_argument(
        "--runtime-diagnostic-output",
        type=Path,
        default=Path(os.environ["ORCA_GOAL_RUNTIME_DIAGNOSTIC_PATH"])
        if os.environ.get("ORCA_GOAL_RUNTIME_DIAGNOSTIC_PATH") else None,
    )
    args = parser.parse_args()
    if not 1 <= args.max_tasks <= 4:
        raise SystemExit("--max-tasks must be between 1 and 4")
    try:
        return run(args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("GOAL_AUTOPILOT=BLOCKED reason=" + type(exc).__name__, flush=True)
        return 80

if __name__ == "__main__":
    raise SystemExit(main())
)
    exception_pattern = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]{0,119})(?::.*)?$")
    for line in _read_tail(stderr_path).splitlines()[-200:]:
        match = frame_pattern.fullmatch(line.rstrip())
        if match:
            frames.append({
                "file": Path(match.group(1)).name[:120],
                "line": int(match.group(2)),
                "function": match.group(3)[:100],
            })
            continue
        stripped = line.strip()
        if stripped and not stripped.startswith(("Traceback ", "During handling ", "The above exception ")):
            candidate = exception_pattern.fullmatch(stripped)
            if candidate:
                exception_type = candidate.group(1)
    return {
        "schema_version": 1,
        "exit_code": exit_code,
        "stdout_markers": stdout_markers[-40:],
        "stderr_traceback_frames": frames[-20:],
        "stderr_exception_type": exception_type,
        "raw_output_included": False,
    }


def _append_hold_diagnostic(path: Path, decision: dict[str, Any], goal: dict[str, Any]) -> None:
    """Persist bounded pre-execution HOLD evidence for REA; never changes authorization."""
    raw_tasks = goal.get("tasks", [])
    tasks = raw_tasks if isinstance(raw_tasks, list) else []
    counts: dict[str, int] = {}
    blocked_tasks: list[dict[str, Any]] = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        status = task.get("status")
        if isinstance(status, str):
            counts[status] = counts.get(status, 0) + 1
        if status not in {"HELD", "FAILED", "IN_PROGRESS"}:
            continue
        item: dict[str, Any] = {}
        for key in ("task_id", "status"):
            value = task.get(key)
            if isinstance(value, str) and value:
                item[key] = value[:120]
        reason = task.get("hold_reason")
        if isinstance(reason, str) and reason and len(reason) <= 100 and reason.replace("_", "").replace("-", "").isalnum():
            item["hold_reason"] = reason
        evidence = task.get("failure_evidence")
        if isinstance(evidence, dict):
            safe_evidence: dict[str, Any] = {}
            for key in ("stage", "reason_code", "result_status", "failure_code"):
                value = evidence.get(key)
                if isinstance(value, str) and len(value) <= 80 and value.replace("_", "").replace("-", "").isalnum():
                    safe_evidence[key] = value
            for key in ("child_exit_code", "result_exit_code"):
                value = evidence.get(key)
                if type(value) is int and -255 <= value <= 255:
                    safe_evidence[key] = value
            if safe_evidence:
                item["failure_evidence"] = safe_evidence
        if item:
            blocked_tasks.append(item)
    reason = decision.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "failed_or_held_task_requires_review" if blocked_tasks else "unclassified_goal_decision"
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": "pre_execution",
        "decision": decision.get("decision") if decision.get("decision") in {"HOLD", "INVALID", "COMPLETE"} else "HOLD",
        "reason": reason if isinstance(reason, str) and len(reason) <= 100 and reason.replace("_", "").replace("-", "").isalnum() else "unclassified_goal_decision",
        "task_id": decision.get("task_id") if isinstance(decision.get("task_id"), str) else None,
        "task_ids": decision.get("task_ids") if isinstance(decision.get("task_ids"), list) and all(isinstance(x, str) for x in decision["task_ids"]) else [],
        "task_counts": counts,
        "blocked_tasks": blocked_tasks[:50],
        "execution_authorized": False,
        "patch_authorized": False,
        "hold_clear_authorized": False,
        "merge_deploy_authorized": False,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")


def _reconcile_claimed_tasks(store: GoalStateStore, task_ids: set[str], output: Path,
                            failed_task_id: str | None = None) -> None:
    if not task_ids:
        return
    loaded = store.read(GOAL_ID)
    if loaded is None:
        raise RuntimeError("goal_state_missing_while_reconciling")
    revision, goal = loaded
    for task in goal["tasks"]:
        if task["task_id"] in task_ids:
            task.pop("completion_evidence", None)
            if task["task_id"] == failed_task_id:
                task["status"] = "HELD"
                task["hold_reason"] = "guarded_runtime_or_evidence_gate_failed"
            else:
                # Earlier tasks in this un-published workflow are not complete
                # in durable state; leave them pending for a later safe cycle.
                task["status"] = "PENDING"
                task.pop("hold_reason", None)
    for criterion in goal["acceptance_criteria"]:
        criterion["verified"] = False
        criterion.pop("evidence_ref", None)
    store.compare_and_swap(GOAL_ID, revision, goal)
    latest = store.read(GOAL_ID)
    if latest is None:
        raise RuntimeError("goal_state_missing_after_reconciliation")
    _write_state(output, latest[1])


def run(args: argparse.Namespace) -> int:
    root = Path(getattr(args, "root", ROOT)).resolve()
    if not root.is_dir():
        raise ValueError("goal_runtime_root_unavailable")
    queue_path = Path(getattr(args, "task_queue", None) or os.environ.get("AUTONOMOUS_LOOP_TASK_QUEUE", ".github/autonomous-loop-tasks.json"))
    state_path, results_path, stop_file = args.state.resolve(), args.results.resolve(), args.stop_file.resolve()
    goal_output = args.goal_state_output.resolve()
    goal_output.unlink(missing_ok=True)
    state = read_json(state_path)
    done = state.get("completed", [])
    if not isinstance(done, list) or not all(isinstance(x, str) for x in done):
        raise ValueError("durable_completed_state_invalid")
    completed = set(done)
    rea_path = Path(os.environ.get(
        "REA_PREFLIGHT_EVIDENCE_PATH",
        str(results_path.with_name("rea-preflight-evaluations.jsonl")),
    ))
    rea_preflight = _record_preflight_rea(rea_path, os.environ.get("GITHUB_SHA", ""), root=root)
    queue_data = read_json(queue_path)
    raw_queue_tasks = queue_data.get("tasks")
    if not isinstance(raw_queue_tasks, list):
        raise ValueError("runtime_queue_tasks_invalid")
    catalog_data = read_json(args.catalog)
    raw_catalog_tasks = catalog_data.get("tasks")
    if not isinstance(raw_catalog_tasks, list):
        raise ValueError("runtime_catalog_tasks_invalid")
    # Keep the exact selected task identity visible across the refill -> Goal bridge
    # boundary. A silent exit-78 made a populated queue indistinguishable from an
    # empty queue, so emit bounded counts and a reason without exposing instructions.
    authorized = _authorized_queue(queue_path, args.catalog, completed)
    # Independently re-check Recovery AI at the Goal bridge boundary. A
    # GOAL_RESUME_TASK_ID only acknowledges the Goal-layer review; it must never
    # bypass a Recovery AI HOLD or a pending post-resume review.
    try:
        from scripts.recovery_ai import RecoveryStore
        recovery_store = RecoveryStore(state_path.parent / "recovery-ai-state.json")
        recovery_store.ensure_initialized()
        blocked_recovery_ids = []
        for candidate in authorized:
            recovery_status = recovery_store.task_hold_status(candidate["task_id"])
            if recovery_status.get("state") != "CLEAR":
                blocked_recovery_ids.append(candidate["task_id"])
    except Exception:
        _append_blocked(
            results_path,
            authorized[0]["task_id"],
            "goal_bridge_recovery_state_unavailable_or_invalid",
        )
        print("GOAL_AUTOPILOT=BLOCKED reason=recovery_state_unavailable_or_invalid", flush=True)
        return 80
    if blocked_recovery_ids:
        _append_blocked(
            results_path,
            blocked_recovery_ids[0],
            "goal_bridge_recovery_hold_requires_explicit_review",
        )
        print(
            "GOAL_AUTOPILOT=BLOCKED reason=recovery_hold_requires_explicit_review "
            f"blocked_count={len(blocked_recovery_ids)}",
            flush=True,
        )
        return 80

    if not authorized:
        queued_ids = {item.get("id") for item in raw_queue_tasks if isinstance(item, dict)}
        catalog_ids = {item.get("id") for item in raw_catalog_tasks if isinstance(item, dict)}
        print(
            "GOAL_AUTOPILOT=BLOCKED reason=no_authorized_tasks "
            f"queue_count={len(raw_queue_tasks)} "
            f"catalog_count={len(raw_catalog_tasks)} "
            f"queue_completed_matches={len(queued_ids.intersection(completed))} "
            f"queue_catalog_matches={len(queued_ids.intersection(catalog_ids))}",
            flush=True,
        )
        goal_state = state.get("goal_autopilot")
        goal_tasks = goal_state.get("tasks") if isinstance(goal_state, dict) else None
        if isinstance(goal_tasks, list) and any(
            isinstance(task, dict) and task.get("status") == "IN_PROGRESS"
            for task in goal_tasks
        ):
            print(
                "GOAL_AUTOPILOT=BLOCKED reason=in_flight_task_requires_reconciliation",
                flush=True,
            )
            return 80
        return 78
    if rea_preflight.get("gate") != "PASS":
        reason = rea_preflight.get("reason_code")
        if not isinstance(reason, str) or not reason:
            reason = "rea_preflight_blocked"
        _append_blocked(
            results_path,
            authorized[0]["task_id"],
            "control_tower_rea:" + reason,
            rea=rea_preflight,
        )
        print("GOAL_AUTOPILOT=BLOCKED reason=rea_preflight_" + reason, flush=True)
        return 0
    with tempfile.TemporaryDirectory(prefix="goal-autopilot-") as tmp:
        store = GoalStateStore(Path(tmp) / "goal.sqlite3")
        claimed_this_run: set[str] = set()
        loaded = _load_goal(store, state, authorized, completed, os.environ.get("GOAL_RESUME_TASK_ID", "").strip())
        if loaded is None:
            raise RuntimeError("goal_state_missing")
        _, goal = loaded
        for _ in range(args.max_tasks):
            if stop_file.exists():
                if claimed_this_run:
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return 80
                return 79
            claim = store.claim_next(GOAL_ID)
            if claim.get("decision") == "COMPLETE":
                break
            if claim.get("decision") != "CLAIMED":
                diagnostics_path = Path(os.environ.get(
                    "GOAL_AUTOPILOT_DIAGNOSTICS_PATH",
                    str(goal_output.with_name("goal-autopilot-hold-evaluations.jsonl")),
                ))
                _append_hold_diagnostic(diagnostics_path, claim, goal)
                if claimed_this_run:
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return 80
                return 79
            claimed_this_run.add(str(claim["task_id"]))
            loaded = store.read(GOAL_ID)
            if loaded is None:
                raise RuntimeError("goal_state_disappeared_after_claim")
            _, claimed_goal = loaded
            selected = next(t for t in authorized if t["task_id"] == claim["task_id"])
            one_task = {
                "id": selected["task_id"], "instruction": selected["instruction"],
                "allowed_paths": selected["allowed_paths"], "execution_approved": True,
            }
            if "recovery_parent_task_id" in selected:
                one_task["recovery_parent_task_id"] = selected["recovery_parent_task_id"]
            if "approval" in selected:
                one_task["approval"] = selected["approval"]
            one_queue = {"version": 1, "max_tasks_per_run": 1, "tasks": [one_task]}
            with tempfile.TemporaryDirectory(prefix="goal-runtime-queue-") as queue_tmp:
                child_queue = Path(queue_tmp) / "queue.json"
                child_queue.write_text(json.dumps(one_queue, ensure_ascii=False) + "\n", encoding="utf-8")
                env = os.environ.copy()
                # The trusted guard needs one short-lived GitHub token for
                # shared STOP and one-time approval checks. Normalize it to one
                # variable; run_guarded_runtime removes it before task execution.
                # Never pass the signing private key beyond this process.
                github_token = (env.get("GITHUB_TOKEN") or env.get("GH_TOKEN") or "").strip()
                env.pop("GH_TOKEN", None)
                if github_token:
                    env["GITHUB_TOKEN"] = github_token
                else:
                    env.pop("GITHUB_TOKEN", None)
                env.pop("ORCA_APPROVAL_PRIVATE_KEY_PEM", None)
                # Resume identity is orchestration-only. Do not leak it into the
                # child runtime or its pytest suite, where it can alter unrelated
                # Goal bridge tests and task selection.
                env.pop("GOAL_RESUME_TASK_ID", None)
                env["AUTONOMOUS_LOOP_TASK_QUEUE"] = str(child_queue)
                env["AUTONOMOUS_LOOP_TASK_CATALOG"] = str(Path(args.catalog).resolve())
                if "recovery_parent_task_id" in selected:
                    env["ORCA_RECOVERY_CHILD_ADMISSION"] = "true"
                if isinstance(selected.get("approval"), dict):
                    env["AUTONOMOUS_RUN_SOURCE"] = "distributed-loop"
                    env["ORCA_SIGNED_TASK_APPROVAL_JSON"] = json.dumps(
                        selected["approval"], ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"),
                    )
                before = len(results_path.read_text(encoding="utf-8").splitlines()) if results_path.exists() else 0
                command = [sys.executable, "scripts/run_minimal_autonomous_loop.py",
                           "--max-tasks", "1", "--stop-file", str(stop_file),
                           "--state", str(state_path), "--results", str(results_path)]
                stdout_path, stderr_path = Path(queue_tmp) / "child.stdout", Path(queue_tmp) / "child.stderr"
                with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
                    child = subprocess.run(
                        command, cwd=root, env=env, check=False,
                        stdout=stdout_file, stderr=stderr_file,
                    )
                # Actions log consumers need an explicit, bounded HALT signal.
                # Never echo arbitrary child output here: it may contain secrets
                # or task-controlled text. Emit only a fixed reason code.
                halt_marker = _child_halt_marker(child.returncode)
                if halt_marker is not None:
                    print(halt_marker, flush=True)
                diagnostic_path = getattr(args, "runtime_diagnostic_output", None)
                if diagnostic_path:
                    def _tail(path: Path) -> str:
                        with path.open("rb") as handle:
                            handle.seek(max(0, path.stat().st_size - 4000))
                            return handle.read().decode("utf-8", errors="replace")
                    diagnostic = {
                        "exit_code": child.returncode,
                        "stdout_tail": _tail(stdout_path),
                        "stderr_tail": _tail(stderr_path),
                    }
                    target = Path(diagnostic_path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(
                        json.dumps(diagnostic, ensure_ascii=False, sort_keys=True) + "\n",
                        encoding="utf-8",
                    )
            lines = results_path.read_text(encoding="utf-8").splitlines() if results_path.exists() else []
            rows = []
            result_lines_valid = True
            for line in lines[before:]:
                try:
                    value = json.loads(line)
                except (TypeError, ValueError):
                    result_lines_valid = False
                    break
                if not isinstance(value, dict):
                    result_lines_valid = False
                    break
                rows.append(value)
            row = _select_task_result(rows, selected["task_id"]) if result_lines_valid else None
            if (
                row is not None
                and child.returncode == 0
                and row.get("finalization_state") == "PROVISIONAL"
                and row.get("status") == "BLOCKED"
                and row.get("task_id") == selected["task_id"]
            ):
                # A provisional REA candidate is not a completed Goal task.
                # Return the run-local claim to PENDING while the workflow
                # performs the exact verifier handoff and guarded finalization.
                _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                return 0
            if (
                row is not None
                and child.returncode == 0
                and row.get("status") == "NO_CHANGE"
                and _valid_success(row, selected["task_id"])
            ):
                # NO_CHANGE is a clean terminal observation: keep the approved
                # task pending, do not count completion, and do not continue.
                _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                return 0
            if row is not None and child.returncode == 0 and _valid_success(row, selected["task_id"]):
                digest = hashlib.sha1(json.dumps(row, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                store.record_result(GOAL_ID, selected["task_id"], status="COMPLETED",
                    completion_evidence={"task_id": selected["task_id"], "verified": True,
                        "evidence_sha": digest, "verification_ref": "run:" + row["run_nonce"],
                        "completed_at": datetime.now(timezone.utc).isoformat()})
                completed.add(selected["task_id"])
                state["completed"] = sorted(completed)
                latest = store.read(GOAL_ID)
                assert latest is not None
                rev, updated = latest
                if all(t["status"] == "COMPLETED" for t in updated["tasks"]):
                    criterion = updated["acceptance_criteria"][0]
                    criterion["verified"] = True
                    criterion["evidence_ref"] = "commit:" + row["produced_sha"]
                    store.compare_and_swap(GOAL_ID, rev, updated)
                _write_state(state_path, state)
                if child.returncode != 0:
                    return child.returncode
            else:
                # Runner sentinels 78/79 mean the guarded child did not execute
                # this task (queue exhaustion or an upstream HOLD/STOP gate).
                # Preserve the sentinel and return the claim to PENDING: marking
                # it HELD here would create a second, stale GoalAutopilot hold
                # that survives after the upstream gate is independently reviewed.
                # This does not clear or bypass Recovery AI / STOP / approval gates.
                if child.returncode in {78, 79}:
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return child.returncode
                if _valid_no_execution_block(row, selected["task_id"], child.returncode):
                    _reconcile_claimed_tasks(store, claimed_this_run, goal_output)
                    return 0
                failure_evidence = _failure_evidence(child.returncode, row)
                store.record_result(
                    GOAL_ID, selected["task_id"], status="HELD",
                    failure_evidence=failure_evidence,
                )
                _reconcile_claimed_tasks(store, claimed_this_run, goal_output, selected["task_id"])
                if row is None:
                    _append_blocked(results_path, selected["task_id"], "goal_runtime_result_missing_or_ambiguous")
                elif child.returncode == 0:
                    _append_blocked(results_path, selected["task_id"], "goal_runtime_independent_evidence_gate_failed")
                return child.returncode or 80
        latest = store.read(GOAL_ID)
        if latest:
            _write_state(goal_output, latest[1])
    return 0

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--stop-file", type=Path, required=True)
    parser.add_argument("--goal-state-output", type=Path, required=True)
    parser.add_argument("--max-tasks", type=int, default=1)
    args = parser.parse_args()
    if not 1 <= args.max_tasks <= 4:
        raise SystemExit("--max-tasks must be between 1 and 4")
    try:
        return run(args)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("GOAL_AUTOPILOT=BLOCKED reason=" + type(exc).__name__, flush=True)
        return 80

if __name__ == "__main__":
    raise SystemExit(main())

"""Minimal, fail-closed autonomous development loop.

This MVP executes at most one queued task by default. A later task is reached
only when the previous guarded runtime returns success. No merge/deploy is
performed here. A kill-switch file or environment variable stops before the
next task.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
# Running this file as `python scripts/run_minimal_autonomous_loop.py` puts
# scripts/ (not the repository root) at sys.path[0]. Add ROOT explicitly so
# fail-closed Recovery AI imports work in GitHub Actions and local invocations.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.loop_failure_codes import extract_safe_failure_code, is_safe_failure_code
QUEUE = Path(os.environ.get("AUTONOMOUS_LOOP_TASK_QUEUE", str(ROOT / ".github" / "autonomous-loop-tasks.json"))).resolve()
POLICY_ADMISSION_REPORT_PATH = Path("/tmp/autonomous-loop-policy-admission.json")
POLICY_ADMISSION_CATALOG_PATH = Path("/tmp/autonomous-loop-policy-runtime-catalog.json")
DEFAULT_STOP_FILE = Path("/tmp/line-bot-autonomous-loop.stop")
ACTIVE_PROCESS: subprocess.Popen[str] | None = None

MAX_TRANSIENT_TASK_RETRIES = 2
TRANSIENT_RETRY_DELAYS_SECONDS = (2, 5)


def recovery_halt_log_marker(task_id: str, result: dict[str, object]) -> str | None:
    """Return a task/fingerprint-bound log marker only for a persisted human HOLD."""
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id):
        return None
    if not isinstance(result, dict) or result.get("status") not in {"FAIL", "TIMEOUT"}:
        return None
    outcome = result.get("recovery_ai")
    decision = outcome.get("decision") if isinstance(outcome, dict) else None
    if (
        not isinstance(outcome, dict)
        or outcome.get("recorded") is not True
        or outcome.get("status") != result.get("status")
        or not isinstance(decision, dict)
        or decision.get("action") != "HOLD"
        or decision.get("task_id") != task_id
        or decision.get("requires_human") is not True
    ):
        return None
    fingerprint = decision.get("fingerprint")
    if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        return None
    return f"MINIMAL_LOOP:HALT task={task_id} fingerprint={fingerprint}"


def run_lfm3_shadow_advisory(env: dict[str, str], audit_dir: Path) -> dict[str, object] | None:
    """Optionally run local LFM3 as non-authoritative advice; never gates task execution."""
    if env.get("RSI_LFM3_SHADOW_ENABLED") != "1" or env.get("GITHUB_ACTIONS", "").casefold() == "true":
        return None
    child_env = env.copy()
    audit_path = Path(child_env.get(
        "RSI_LFM3_SHADOW_AUDIT_PATH",
        str(audit_dir / "lfm3-rea-shadow.jsonl"),
    ))
    record: dict[str, object] = {
        "mode": "SHADOW_ONLY",
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
        "hold_clear_authorized": False,
    }
    try:
        completed = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "run_lfm3_rea_shadow.py")],
            cwd=ROOT,
            env=child_env,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        raw = completed.stdout or ""
        record["output_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        record["runner_exit_code"] = completed.returncode
        try:
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("result_not_object")
            record["gate"] = result.get("gate", "BLOCKED")
            record["reason_code"] = result.get("reason_code", "missing_reason_code")
        except (ValueError, TypeError):
            record["gate"] = "BLOCKED"
            record["reason_code"] = "shadow_result_invalid"
    except Exception as exc:
        record["gate"] = "BLOCKED"
        record["reason_code"] = "shadow_runner_" + type(exc).__name__
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
    return record



def _safe_child_worker_failure_code(output: str) -> str | None:
    """Extract only canonical failure codes from guarded, redacted child markers."""
    if not isinstance(output, str) or not output:
        return None
    matches: list[str] = []
    for line in output.splitlines()[-80:]:
        prefix = None
        for candidate in (
            "GOAL_WORKER_SANDBOX=CHILD_STDOUT ",
            "GOAL_WORKER_SANDBOX=CHILD_STDERR ",
        ):
            if line.startswith(candidate):
                prefix = candidate
                break
        if prefix is None:
            continue
        try:
            decoded = json.loads(line[len(prefix):])
        except (TypeError, ValueError):
            continue
        if isinstance(decoded, str):
            from core.loop_failure_codes import failure_code_category
            explicit = re.findall(
                r"(?m)^GOAL_WORKER_FAILURE_CODE=([a-z][a-z0-9_]{0,79})$",
                decoded,
            )
            for candidate_code in explicit:
                if (
                    is_safe_failure_code(candidate_code)
                    and failure_code_category(candidate_code) not in {
                        "rate_limited", "service_unavailable", "network_transient",
                    }
                ):
                    matches.append(candidate_code)
            code = extract_safe_failure_code(decoded)
            if code is not None:
                # Child text is diagnostic, never retry authority. Do not promote
                # transient-looking strings into retry-eligible result fields.
                if failure_code_category(code) not in {
                    "rate_limited", "service_unavailable", "network_transient",
                }:
                    matches.append(code)
    if not matches:
        return None
    # The canonical extractor already prioritizes security evidence within a
    # marker. Across markers, use the same deterministic severity ordering.
    from core.loop_failure_codes import failure_code_category
    severity = {
        "security_violation": 3, "invalid_evidence": 2, "provider_error": 2,
        "invalid_task": 1, "rate_limited": 0, "service_unavailable": 0,
        "network_transient": 0,
    }
    return min(matches, key=lambda code: (-severity.get(failure_code_category(code) or "", -1), -len(code), code))

def _safe_runtime_failure_evidence(payload: dict[str, object]) -> dict[str, object] | None:
    """Preserve only bounded runtime reason/class evidence; never copy raw output."""
    evidence = payload.get("failure_evidence")
    if isinstance(evidence, dict):
        code = evidence.get("reason_code")
        exception_class = evidence.get("exception_class")
        if (
            isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code)
            and isinstance(exception_class, str)
            and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,79}", exception_class)
            and evidence.get("raw_output_included") is False
        ):
            sanitized = {
                "reason_code": code,
                "exception_class": exception_class,
                "raw_output_included": False,
            }
            diagnostics = evidence.get("diagnostics")
            allowed = {
                "worker_returncode", "patch_exists", "patch_size",
                "expected_patch_ready_returncode", "metadata_schema_valid",
                "base_sha_matches", "worker_head_sha_matches",
                "worker_returncode_matches", "patch_size_matches",
                "patch_digest_matches",
            }
            if isinstance(diagnostics, dict) and set(diagnostics).issubset(allowed):
                sanitized["diagnostics"] = diagnostics
            return sanitized
    code = payload.get("runtime_error_code")
    exception_class = payload.get("runtime_error_class")
    if (
        isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code)
        and isinstance(exception_class, str)
        and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,79}", exception_class)
    ):
        return {
            "reason_code": code,
            "exception_class": exception_class,
            "raw_output_included": False,
        }
    return None


def _safe_child_worker_exit_code(output: str) -> int | None:
    """Extract only the bounded numeric exit code from the trusted sandbox marker."""
    if not isinstance(output, str) or not output:
        return None
    for line in reversed(output.splitlines()[-80:]):
        match = re.fullmatch(r"GOAL_WORKER_SANDBOX=CHILD_EXIT returncode=(-?\d{1,3})", line)
        if match is not None:
            code = int(match.group(1))
            return code if -255 <= code <= 255 else None
    return None


def transient_retry_code(result: dict[str, object]) -> str | None:
    """Return only an explicitly recognized transient provider failure code."""
    if not isinstance(result, dict) or result.get("status") != "FAIL":
        return None
    evidence = " ".join(
        str(result.get(key, ""))
        for key in ("failure_code", "failure_reason", "error", "provider_error")
    )
    code = extract_safe_failure_code(evidence)
    return code if code in {
        "provider_rate_limited",
        "provider_service_unavailable",
        "provider_network_transient",
    } else None


def retry_is_safe(result: dict[str, object], *, current_head: str, working_tree_clean: bool) -> bool:
    """Retry only known transient failures with unchanged repository state."""
    base_sha = result.get("base_sha")
    produced_sha = result.get("produced_sha")
    return bool(
        transient_retry_code(result)
        and working_tree_clean is True
        and isinstance(base_sha, str)
        and isinstance(produced_sha, str)
        and _valid_sha(base_sha)
        and base_sha == produced_sha == current_head
    )


EXIT_NOT_RUN = 78
NOT_RUN_REASON_QUEUE_EMPTY = "queue_empty"
VALID_RUNTIME_STATUSES = frozenset({"PASS", "NO_CHANGE"})

def is_verified_pending_review(
    task_rows: object,
    reconciliation: object,
) -> bool:
    """Validate the exact same-task/same-SHA verifier pass without granting completion."""
    if not isinstance(task_rows, list) or len(task_rows) != 1:
        return False
    row = task_rows[0]
    if not isinstance(row, dict) or not isinstance(reconciliation, dict):
        return False
    base_sha = row.get("base_sha")
    produced_sha = row.get("produced_sha")
    verification = row.get("independent_verification")
    recovery = row.get("recovery_ai")
    expected_authority = (
        "execution_authorized", "patch_authorized", "hold_clear_authorized",
        "recovery_ai_resume_authorized", "merge_deploy_authorized",
    )
    if (
        row.get("status") != "BLOCKED"
        or row.get("failure_reason") != "rea_artifact_hold"
        or row.get("finalization_state") != "FINALIZED_PENDING_REVIEW"
        or row.get("task_completed") is not False
        or row.get("review_state") != "HUMAN_REVIEW_REQUIRED"
        or not isinstance(row.get("task_id"), str)
        or not row["task_id"]
        or not isinstance(base_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", base_sha)
        or not isinstance(produced_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", produced_sha)
        or base_sha == produced_sha
        or not isinstance(verification, dict)
        or verification.get("status") != "VERIFIED_PENDING_REVIEW"
        or verification.get("candidate_sha") != produced_sha
        or not isinstance(verification.get("candidate_branch"), str)
        or not re.fullmatch(r"rea-candidate/[1-9][0-9]{0,19}", verification["candidate_branch"])
        or type(verification.get("verification_run_id")) is not int
        or verification["verification_run_id"] <= 0
        or any(verification.get(key) is not False for key in expected_authority)
        or not isinstance(recovery, dict)
        or recovery.get("status") != "BLOCKED"
        or recovery.get("verified") is not False
        or recovery.get("independent_verification") != verification
        or reconciliation.get("status") != "VERIFIED_PENDING_REVIEW"
        or reconciliation.get("reason_code") != "independent_verification_passed_human_review_required"
        or reconciliation.get("task_id") != row["task_id"]
        or reconciliation.get("base_sha") != base_sha
        or reconciliation.get("produced_sha") != produced_sha
        or reconciliation.get("candidate_branch") != verification["candidate_branch"]
        or reconciliation.get("verification_run_id") != verification["verification_run_id"]
        or reconciliation.get("task_completed") is not False
        or reconciliation.get("completion_authorized") is not False
        or reconciliation.get("human_review_required") is not True
        or reconciliation.get("recovery_ai_status") != "BLOCKED"
        or reconciliation.get("recovery_ai_hold_preserved") is not True
        or reconciliation.get("control_tower_stop_preserved") is not True
        or any(reconciliation.get(key) is not False for key in expected_authority)
    ):
        return False
    return True


def classify_final_outcome(
    task_statuses: list[str],
    *,
    loop_outcome: str,
    publish_outcome: str,
    state_outcome: str,
    sheets_outcome: str,
    recovery_outcome: str | None = None,
    queue_empty: bool = False,
    all_tasks_held: bool = False,
    requested_tasks: int | None = None,
    queue_completed: int | None = None,
    queue_total: int | None = None,
    execution_approval_blocked: bool = False,
    pre_execution_blocked: bool = False,
    verified_pending_review: bool = False,
) -> tuple[str, str]:
    """Fail closed when task evidence, requested work, or a post-run gate is missing."""
    if pre_execution_blocked:
        return "BLOCKED", "pre_execution_blocked"
    successful = {"PASS", "NO_CHANGE"}
    # A catalog whose remaining tasks are all held must stay BLOCKED even when
    # the generated runtime queue is empty. Otherwise queue_empty masks the hold gate.
    if queue_empty and not all_tasks_held:
        if task_statuses != ["NOT_RUN"] or loop_outcome != "success":
            return "BLOCKED", "queue_empty_evidence_mismatch"
        failed_gates = [
            name for name, outcome in (
                ("publish", publish_outcome),
                ("state", state_outcome),
                ("sheets", sheets_outcome),
                # Recovery persistence is an additional gate only when it was
                # actually attempted/reported. Missing is not the same as failure.
                *([("recovery_ai_persistence", recovery_outcome)] if recovery_outcome not in (None, "skipped") else []),
            )
            if outcome != "success"
        ]
        if failed_gates:
            return "BLOCKED", "queue_empty_post_run_gate_failed:" + ",".join(failed_gates)
        return "NOT_RUN", "queue_empty"

    if all_tasks_held:
        # A held task can remain counted in the runtime queue even though the
        # runner correctly emits no task row. With an explicit all-held marker,
        # NOT_RUN plus zero completed tasks is a genuine held-queue BLOCKED result
        # whether the held item is counted in queue_total or the refill queue is
        # empty. This changes reporting only; it never authorizes execution.
        held_queue_not_run = (
            task_statuses == ["NOT_RUN"]
            and loop_outcome == "success"
            and isinstance(queue_total, int)
            and queue_total >= 0
            and queue_completed == 0
        )
        if (task_statuses != ["BLOCKED"] and not held_queue_not_run) or loop_outcome != "success":
            return "BLOCKED", "held_queue_evidence_mismatch"
        failed_gates = [
            name for name, outcome in (
                ("publish", publish_outcome),
                ("state", state_outcome),
                ("sheets", sheets_outcome),
                # Recovery persistence is an additional gate only when it was
                # actually attempted/reported. Missing is not the same as failure.
                *([("recovery_ai_persistence", recovery_outcome)] if recovery_outcome not in (None, "skipped") else []),
            )
            if outcome != "success"
        ]
        if failed_gates:
            return "BLOCKED", "held_queue_post_run_gate_failed:" + ",".join(failed_gates)
        return "BLOCKED", "all_pending_tasks_held"

    # A verified candidate awaiting human review is a completed automation
    # handoff, not a completed task. Require every persistence/ledger gate and
    # the deliberate provisional publish skip; never mark the task complete.
    if verified_pending_review:
        if (
            task_statuses != ["BLOCKED"]
            or loop_outcome != "success"
            or publish_outcome != "skipped"
            or state_outcome != "success"
            or sheets_outcome != "success"
            or recovery_outcome != "success"
        ):
            return "BLOCKED", "verified_pending_review_post_run_gate_mismatch"
        return "VERIFIED_PENDING_REVIEW", "exact_sha_verification_passed_review_required"

    # A failed task-bound approval gate runs before the task runner. It is a
    # verified no-execution BLOCKED outcome, not missing task-result evidence.
    if execution_approval_blocked and not task_statuses:
        return "BLOCKED", "execution_approval_blocked"

    if not task_statuses:
        return "BLOCKED", "missing_task_evidence"
    invalid = [status for status in task_statuses if status not in successful | {"BLOCKED"}]
    if "FAIL" in task_statuses or invalid:
        return "FAILED", "task_status:" + ",".join(status for status in task_statuses if status == "FAIL" or status in invalid)
    if "BLOCKED" in task_statuses:
        return "BLOCKED", "task_execution_gate_blocked"

    gate_outcomes = [
        ("loop", loop_outcome),
        ("publish", publish_outcome),
        ("state", state_outcome),
        ("sheets", sheets_outcome),
    ]
    # A NO_CHANGE result has no candidate-bearing Recovery AI transition.
    # The workflow intentionally skips durable Recovery AI writes in that case;
    # accept only that exact skip while retaining the gate for every PASS/mixed run.
    recovery_skip_is_safe = (
        recovery_outcome == "skipped"
        and bool(task_statuses)
        and all(status == "NO_CHANGE" for status in task_statuses)
        and loop_outcome == "success"
    )
    if recovery_outcome is not None and not recovery_skip_is_safe:
        gate_outcomes.append(("recovery_ai_persistence", recovery_outcome))
    failed_gates = [
        name for name, outcome in gate_outcomes
        if outcome != "success"
    ]
    if failed_gates:
        return "FAILED", "post_run_gate_failed:" + ",".join(failed_gates)

    if requested_tasks is not None and queue_completed is not None and queue_total is not None:
        if len(task_statuses) < requested_tasks and queue_completed < queue_total:
            return "INCOMPLETE", "requested_task_limit_not_met"
    if all(status == "NO_CHANGE" for status in task_statuses):
        return "NO_CHANGE", "all_tasks_no_change"
    return "COMPLETED", "required_gates_passed"


INCIDENT_CATEGORIES = frozenset({"local_job_failed", "vault_write_failed"})
INCIDENT_DETAILS = frozenset({
    "OSError", "PermissionError", "FileNotFoundError", "IsADirectoryError",
    "NotADirectoryError", "RuntimeError", "ValueError", "TypeError", "KeyError",
    "AttributeError", "UnicodeDecodeError",
})
INCIDENT_SOURCE_PATHS = [
    "core/obsidian_bridge.py",
    "obsidian_loop_dispatch.py",
    "routes/obsidian_bridge.py",
    "scripts/obsidian_mac_bridge.py",
    "scripts/obsidian_mac_startup.py",
]
INCIDENT_TEST_PATHS = [
    "tests/test_obsidian_autorepair_dispatch.py",
    "tests/test_obsidian_mac_bridge.py",
    "tests/test_obsidian_mac_startup.py",
]


def incident_tasks(category: str, detail: str, job_id: str | None) -> list[dict[str, object]]:
    """Build two bounded repair/test tasks from an allowlisted incident taxonomy."""
    if category not in INCIDENT_CATEGORIES or detail not in INCIDENT_DETAILS:
        raise ValueError("incident category/detail is not allowlisted")
    if job_id is not None:
        if not isinstance(job_id, str) or not job_id.isascii() or not job_id.isdigit():
            raise ValueError("incident job ID is invalid")
        if not 1 <= int(job_id) <= 2**31 - 1 or len(job_id) > 10:
            raise ValueError("incident job ID is out of range")

    job_label = job_id if job_id is not None else "not-provided"
    context = f"Sanitized incident: category={category}, exception_class={detail}, job_id={job_label}."
    source_instruction = (
        f"{context} Investigate the Obsidian bridge implementation and tests in this repository. "
        "This is the source-repair stage. Identify one reproducible defect that plausibly matches "
        "the category and exception class, then make the smallest source-only correction if justified. "
        "If evidence instead indicates a normal user-input rejection, vault permission/configuration "
        "problem, or no code defect, make no source change. Never weaken path validation, approval, "
        "overwrite protection, authentication, kill switches, or fail-closed behavior. "
        "Do not access vault contents, secrets, production services, external APIs/websites, camera, "
        "or OS UI. Do not edit workflow/config/secret/control-plane files and do not merge/deploy. "
        "One source file maximum; run the available automated tests and report evidence."
    )
    test_instruction = (
        f"{context} This is the regression-test stage following the guarded source review. "
        "Add or strengthen exactly one focused test proving the source behavior for the indicated "
        "category/exception class, using dummy data only. Never make the test pass by weakening a guard. "
        "Do not access vault contents, secrets, production services, external APIs/websites, camera, "
        "or OS UI. Do not edit workflow/config/secret/control-plane files and do not merge/deploy. "
        "One test file maximum; run the available automated tests and report evidence."
    )
    suffix = f"{category}-{detail.lower()}"
    return [
        {
            "id": f"obsidian-bridge-fix-{suffix}",
            "instruction": source_instruction,
            "allowed_paths": INCIDENT_SOURCE_PATHS,
        },
        {
            "id": f"obsidian-bridge-regression-{suffix}",
            "instruction": test_instruction,
            "allowed_paths": INCIDENT_TEST_PATHS,
        },
    ]


def load_tasks() -> list[dict[str, object]]:
    data = json.loads(QUEUE.read_text(encoding="utf-8"))
    tasks = data.get("tasks", [])
    if not isinstance(tasks, list):
        raise ValueError("task queue must contain a list")
    result = []
    for task in tasks:
        if not isinstance(task, dict) or not task.get("id") or not task.get("instruction"):
            raise ValueError("each task needs id and instruction")
        allowed_paths = task.get("allowed_paths")
        if not isinstance(allowed_paths, list) or not allowed_paths or not all(isinstance(path, str) and path.strip() for path in allowed_paths):
            raise ValueError("each task needs non-empty allowed_paths")
        normalized = {
            "id": str(task["id"]),
            "instruction": str(task["instruction"]),
            "allowed_paths": [path.strip() for path in allowed_paths],
        }
        recovery_parent_task_id = task.get("recovery_parent_task_id")
        if recovery_parent_task_id is not None:
            if (
                not isinstance(recovery_parent_task_id, str)
                or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", recovery_parent_task_id)
            ):
                raise ValueError("invalid recovery parent task ID")
            normalized["recovery_parent_task_id"] = recovery_parent_task_id
        # Transport the opaque signed approval to run_task. This queue field is
        # untrusted input: run_guarded_runtime independently verifies its
        # Ed25519 signature against the exact task/base/path/instruction tuple.
        # Dropping it here silently erased the approval before that verifier.
        approval = task.get("approval")
        if isinstance(approval, dict):
            normalized["approval"] = approval
        result.append(normalized)
    return result


def load_completed(state_file: Path) -> set[str]:
    if not state_file.exists():
        return set()
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("autonomous loop state is invalid")
    completed = data.get("completed", [])
    if not isinstance(completed, list) or not all(isinstance(item, str) and item.strip() for item in completed):
        raise ValueError("autonomous loop state completed must be a string list")
    return {item.strip() for item in completed}


def recovery_record_blocks_task(record: dict) -> bool:
    """Fail closed for held tasks or resumed tasks awaiting explicit review."""
    if not isinstance(record, dict):
        raise ValueError("recovery record must be an object")
    if not record:
        return False
    if "held" not in record or not isinstance(record.get("held"), bool):
        raise ValueError("recovery hold state is ambiguous")
    review = record.get("resume_requires_review", False)
    if not isinstance(review, bool):
        raise ValueError("recovery resume-review state is ambiguous")
    return record["held"] is True or review is True

def recovery_identity_for_catalog_task(task: dict) -> str:
    """Resolve a Recovery child to its parent identity for HOLD enforcement."""
    if not isinstance(task, dict):
        raise ValueError("catalog task must be an object")
    task_id = task.get("id")
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id):
        raise ValueError("catalog task identity invalid")
    parent_id = task.get("recovery_parent_task_id")
    if parent_id is None:
        return task_id
    if not isinstance(parent_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", parent_id):
        raise ValueError("recovery parent identity invalid")
    return parent_id


def stopped(stop_file: Path) -> bool:
    raw = os.environ.get("AUTONOMOUS_LOOP_STOP", "").strip()
    if raw and raw.casefold() not in {"0", "false", "no", "off"}:
        return True
    try:
        return stop_file.exists()
    except OSError:
        return True


def artifact_stop_state(stop_file: Path) -> str:
    """Resolve local and shared emergency STOP; uncertainty is not INACTIVE."""
    try:
        from core.emergency_stop import get_status, local_stop_active
        from core.immediate_stop import ImmediateStopController

        if stopped(stop_file) or local_stop_active(ROOT) or ImmediateStopController().is_stopped():
            return "ACTIVE"
        repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
        token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
        if repository != "nonkun12/line-bot" or not token:
            return "UNKNOWN"
        return "ACTIVE" if get_status(repository, token) else "INACTIVE"
    except Exception as exc:
        # Keep the fail-closed decision, but expose a bounded diagnostic code so
        # isolated workers can distinguish missing identity, API denial, and
        # transport failures without ever printing credentials or response bodies.
        detail = str(exc).strip()
        safe_detail = detail if detail and len(detail) <= 80 and re.fullmatch(r"[A-Za-z0-9_:-]+", detail) else type(exc).__name__
        print(f"EMERGENCY_STOP=UNVERIFIABLE reason={safe_detail}", file=sys.stderr)
        return "UNKNOWN"


def _valid_sha(value: object) -> bool:
    text = str(value or "")
    return len(text) == 40 and all(ch in "0123456789abcdef" for ch in text.lower())


def _git_head() -> str:
    completed = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if completed.returncode != 0:
        return ""
    return completed.stdout.strip()


def _git_checked(*args: str) -> tuple[int, str]:
    completed = subprocess.run(("git", "-C", str(ROOT), *args), capture_output=True, text=True, timeout=15)
    return completed.returncode, completed.stdout.strip()


def _safe_catalog_failure_reason(exc: BaseException) -> str:
    """Expose only a bounded internal reason code; never leak exception details."""
    detail = str(exc).strip()
    if re.fullmatch(r"[a-z0-9_]{1,80}", detail):
        return detail
    return type(exc).__name__.casefold()


def _load_registered_catalog(evidence_sha: str) -> list[dict[str, object]]:
    """Load task definitions from version-controlled catalogs at the selection commit.

    The runtime queue is intentionally not a source of trust: it only selects
    among definitions reviewed into one of the repository catalogs.
    """
    if not _valid_sha(evidence_sha):
        raise ValueError("catalog evidence SHA is invalid")
    # The runtime queue is mutable scheduling input, not a trust source.
    # Only the separately reviewed catalog may register executable task IDs.
    catalog_paths = (
        ".github/autonomous-loop-task-catalog.json",
    )
    definitions: dict[str, dict[str, object]] = {}
    base_catalog_tasks: list[dict[str, object]] = []
    for path in catalog_paths:
        code, raw = _git_checked("show", f"{evidence_sha}:{path}")
        if code != 0:
            raise ValueError("versioned task catalog unavailable")
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("versioned task catalog is invalid") from exc
        tasks = payload.get("tasks") if isinstance(payload, dict) else None
        if not isinstance(tasks, list):
            raise ValueError("versioned task catalog has no task list")
        base_catalog_tasks.extend(tasks)
        for entry in tasks:
            if not isinstance(entry, dict):
                raise ValueError("versioned task definition is invalid")
            task_id = entry.get("id")
            instruction = entry.get("instruction")
            allowed_paths = entry.get("allowed_paths")
            if (
                not isinstance(task_id, str)
                or not task_id.strip()
                or not isinstance(instruction, str)
                or not instruction.strip()
                or not isinstance(allowed_paths, list)
                or not allowed_paths
                or not all(isinstance(item, str) and item.strip() for item in allowed_paths)
            ):
                raise ValueError("versioned task definition is invalid")
            repair_approved = entry.get("repair_approved", False)
            if not isinstance(repair_approved, bool):
                raise ValueError("versioned repair approval must be boolean")
            normalized = {
                "id": task_id,
                "instruction": instruction,
                "allowed_paths": [item.strip() for item in allowed_paths],
                # Repair is a distinct privilege; absent means explicitly disabled.
                "execution_approved": entry.get("execution_approved") is True,
                "repair_approved": repair_approved,
            }
            previous = definitions.get(task_id)
            if previous is not None and previous != normalized:
                raise ValueError("conflicting versioned task definitions")
            definitions[task_id] = normalized

    if os.environ.get("ORCA_RECOVERY_CHILD_ADMISSION", "").casefold() == "true":
        # A run-scoped Recovery AI child may be admitted only when the exact
        # appended catalog entry is backed by the one-time Ed25519 approval
        # already verified by Orca Admission. The queue is not itself trusted:
        # its descriptor must match the signed task and immutable base catalog.
        try:
            runtime_queue = json.loads(QUEUE.read_text(encoding="utf-8"))
            queued_tasks = runtime_queue.get("tasks") if isinstance(runtime_queue, dict) else None
            snapshot_path = Path(os.environ.get("AUTONOMOUS_LOOP_TASK_CATALOG", "")).resolve()
            snapshot_bytes = snapshot_path.read_bytes()
            snapshot = json.loads(snapshot_bytes.decode("utf-8"))
            snapshot_tasks = snapshot.get("tasks") if isinstance(snapshot, dict) else None
        except (OSError, UnicodeError, TypeError, ValueError):
            raise ValueError("recovery_child_admission_evidence_unavailable") from None
        if (not isinstance(queued_tasks, list) or len(queued_tasks) != 1
                or not isinstance(queued_tasks[0], dict)
                or not isinstance(snapshot_tasks, list)
                or len(snapshot_tasks) != len(base_catalog_tasks) + 1
                or snapshot_tasks[:-1] != base_catalog_tasks):
            raise ValueError("recovery_child_catalog_base_mismatch")
        queued = queued_tasks[0]
        child = snapshot_tasks[-1]
        parent_id = child.get("recovery_parent_task_id") if isinstance(child, dict) else None
        parents = [row for row in base_catalog_tasks
                   if isinstance(row, dict) and row.get("id") == parent_id]
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        run_attempt = os.environ.get("GITHUB_RUN_ATTEMPT", "")
        if (not isinstance(child, dict) or len(parents) != 1 or not isinstance(parent_id, str) or not parent_id
                or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
                or not re.fullmatch(r"[1-9][0-9]{0,5}", run_attempt)
                or child.get("id") != f"{parent_id}-r{run_id}a{run_attempt}"
                or child.get("recovery_requires_human_approval") is not True):
            raise ValueError("recovery_child_lineage_invalid")
        parent = parents[0]
        recovery_keys = {
            "recovery_parent_task_id", "recovery_source_lease_id",
            "recovery_source_evidence_sha256", "recovery_decision_fingerprint",
            "recovery_evidence_sha256", "recovery_queue_revision",
            "recovery_queue_ref_sha", "recovery_requires_human_approval",
        }
        if (set(child) != set(parent) | recovery_keys
                or any(child.get(key) != value for key, value in parent.items()
                       if key not in {"id", "instruction"})):
            raise ValueError("recovery_child_definition_mismatch")
        lineage_values = {
            "source_lease_id": child.get("recovery_source_lease_id"),
            "source_evidence_sha256": child.get("recovery_source_evidence_sha256"),
            "decision_fingerprint": child.get("recovery_decision_fingerprint"),
            "recovery_hold_evidence_sha256": child.get("recovery_evidence_sha256"),
            "source_queue_revision": child.get("recovery_queue_revision"),
            "source_queue_ref_sha": child.get("recovery_queue_ref_sha"),
        }
        if (not isinstance(lineage_values["source_lease_id"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", lineage_values["source_lease_id"])
                or not isinstance(lineage_values["source_evidence_sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", lineage_values["source_evidence_sha256"])
                or not isinstance(lineage_values["decision_fingerprint"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", lineage_values["decision_fingerprint"])
                or not isinstance(lineage_values["recovery_hold_evidence_sha256"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", lineage_values["recovery_hold_evidence_sha256"])
                or type(lineage_values["source_queue_revision"]) is not int
                or lineage_values["source_queue_revision"] < 0
                or not isinstance(lineage_values["source_queue_ref_sha"], str)
                or not re.fullmatch(r"[0-9a-f]{40}", lineage_values["source_queue_ref_sha"])):
            raise ValueError("recovery_child_lineage_invalid")
        expected_lineage = (
            "Recovery lineage (verified evidence; not execution permission): "
            + f"parent_task_id={parent_id}; source_lease_id={lineage_values['source_lease_id']}; "
            + f"source_failure_evidence_sha256={lineage_values['source_evidence_sha256']}; "
            + f"recovery_decision_fingerprint={lineage_values['decision_fingerprint']}; "
            + f"recovery_hold_evidence_sha256={lineage_values['recovery_hold_evidence_sha256']}; "
            + f"source_queue_revision={lineage_values['source_queue_revision']}; "
            + f"source_queue_ref_sha={lineage_values['source_queue_ref_sha']}"
        )
        if (not isinstance(parent.get("instruction"), str)
                or child.get("instruction") != parent["instruction"].rstrip() + "\n\n" + expected_lineage
                or child.get("allowed_paths") != parent.get("allowed_paths")
                or child.get("execution_approved") is not True
                or any(child.get(key) != parent.get(key) for key in (
                    "repair_approved", "kind", "priority", "risk_level"
                ) if key in parent)):
            raise ValueError("recovery_child_definition_mismatch")
        task_id = queued.get("id")
        instruction = queued.get("instruction")
        paths = queued.get("allowed_paths")
        approval = queued.get("approval")
        if (set(queued) - {"id", "instruction", "allowed_paths", "execution_approved", "approval", "recovery_parent_task_id"}
                or task_id != child.get("id") or queued.get("recovery_parent_task_id") != parent_id
                or instruction != child.get("instruction")
                or paths != child.get("allowed_paths") or queued.get("execution_approved") is not True
                or not isinstance(instruction, str) or not instruction.strip()
                or not isinstance(paths, list) or not paths):
            raise ValueError("recovery_child_queue_mismatch")
        raw_keys = os.environ.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "")
        try:
            public_keys = json.loads(raw_keys)
            descriptor = {
                "task_id": task_id,
                "base_sha": evidence_sha,
                "allowed_paths": paths,
                "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
            }
            from scripts.orca_approval_verifier import build_ed25519_verifier
            verifier = build_ed25519_verifier(public_keys)
            verified = verifier(approval, descriptor)
        except Exception:
            raise ValueError("recovery_child_signature_invalid") from None
        if verified is not True:
            raise ValueError("recovery_child_signature_invalid")
        if task_id in definitions:
            raise ValueError("recovery_child_task_id_already_registered")
        definitions[task_id] = {
            "id": task_id,
            "instruction": instruction,
            "allowed_paths": list(paths),
            "execution_approved": True,
            "repair_approved": False,
            "recovery_parent_task_id": parent_id,
        }
    if os.environ.get("AUTONOMOUS_TEST_ADMISSION_POLICY", "").casefold() == "true":
        catalog_path = Path(os.environ.get("AUTONOMOUS_LOOP_TASK_CATALOG", "")).resolve()
        if catalog_path != POLICY_ADMISSION_CATALOG_PATH.resolve():
            raise ValueError("run_local_policy_catalog_path_invalid")
        try:
            report = json.loads(POLICY_ADMISSION_REPORT_PATH.read_text(encoding="utf-8"))
            catalog_bytes = catalog_path.read_bytes()
            policy_catalog = json.loads(catalog_bytes.decode("utf-8"))
            runtime_queue = json.loads(QUEUE.read_text(encoding="utf-8"))
            queued_tasks = runtime_queue.get("tasks") if isinstance(runtime_queue, dict) else None
            if not isinstance(queued_tasks, list) or len(queued_tasks) != 1 or not isinstance(queued_tasks[0], dict):
                raise ValueError("run_local_policy_runtime_queue_invalid")
            task_id = queued_tasks[0].get("id")
            allowed_paths = queued_tasks[0].get("allowed_paths")
            queued_instruction = queued_tasks[0].get("instruction")
        except (OSError, UnicodeError, TypeError, ValueError) as exc:
            raise ValueError("run_local_policy_evidence_unavailable") from exc
        if not isinstance(report, dict) or not isinstance(policy_catalog, dict):
            raise ValueError("run_local_policy_evidence_invalid")
        digest = report.get("admitted_catalog_sha256")
        if (
            report.get("status") != "POLICY_ADMITTED"
            or report.get("policy_version") != "test-only-append-v1"
            or report.get("base_sha") != evidence_sha
            or report.get("admitted_task_id") != task_id
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
            or not hmac.compare_digest(hashlib.sha256(catalog_bytes).hexdigest(), digest)
            or not isinstance(allowed_paths, list)
            or len(allowed_paths) != 1
            or report.get("admitted_allowed_path") != allowed_paths[0]
        ):
            raise ValueError("run_local_policy_evidence_mismatch")
        from scripts.autonomous_task_target_allowlist import TARGETS, TEST_ONLY_TASK_TARGETS
        allowed_test_paths = {test_path for _, test_path in TARGETS}
        if (
            not isinstance(task_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", task_id)
            or (
                allowed_paths[0] not in allowed_test_paths
                and TEST_ONLY_TASK_TARGETS.get(task_id) != allowed_paths[0]
            )
        ):
            raise ValueError("run_local_policy_target_not_allowlisted")
        policy_tasks = policy_catalog.get("tasks")
        if not isinstance(policy_tasks, list):
            raise ValueError("run_local_policy_catalog_base_mismatch")

        # Owner-approved tasks may already be part of the immutable base
        # catalog. In that path the runtime snapshot must be byte-semantically
        # identical to the complete base task list; the queued identity must
        # match the one unique, explicitly execution-approved base entry.
        base_matches = [
            entry for entry in base_catalog_tasks
            if isinstance(entry, dict) and entry.get("id") == task_id
        ]
        if policy_tasks == base_catalog_tasks:
            if (
                len(base_matches) != 1
                or base_matches[0].get("execution_approved") is not True
                or base_matches[0].get("allowed_paths") != allowed_paths
                or base_matches[0].get("instruction") != queued_instruction
                or not isinstance(base_matches[0].get("instruction"), str)
                or not base_matches[0]["instruction"].strip()
                or task_id not in definitions
                or definitions[task_id].get("execution_approved") is not True
            ):
                raise ValueError("run_local_policy_task_definition_invalid")
        else:
            # The separate run-local admission path may append exactly one
            # newly approved task. Every pre-existing definition must remain
            # unchanged and the appended identity must not already exist.
            if (
                len(policy_tasks) != len(base_catalog_tasks) + 1
                or policy_tasks[:-1] != base_catalog_tasks
            ):
                raise ValueError("run_local_policy_catalog_base_mismatch")
            extra = policy_tasks[-1]
            if (
                not isinstance(extra, dict)
                or extra.get("id") != task_id
                or extra.get("execution_approved") is not True
                or extra.get("allowed_paths") != allowed_paths
                or extra.get("instruction") != queued_instruction
                or not isinstance(extra.get("instruction"), str)
                or not extra["instruction"].strip()
                or task_id in definitions
            ):
                raise ValueError("run_local_policy_task_definition_invalid")
            definitions[task_id] = {
                "id": task_id,
                "instruction": queued_instruction,
                "allowed_paths": list(allowed_paths),
                "execution_approved": True,
                "repair_approved": False,
            }
        # The distributed workflow has already performed a real, run-local
        # inference and records that proof in GITHUB_ENV. Accept only this exact
        # free local provider/model tuple; never fall back to a hosted API.
        local_provider = os.environ.get("LOCAL_MODEL_PROVIDER", "").casefold()
        local_model = os.environ.get("RSI_LOCAL_TASK_MODEL_NAME", "").strip()
        local_verified = os.environ.get("LOCAL_MODEL_INFERENCE_VERIFIED", "").casefold() == "true"
        if (
            os.environ.get("RSI_MODEL_PROVIDER", "").casefold() != "litert-lm"
            or local_provider != "litert-lm"
            or local_model != "gemma4-e2b"
            or local_verified is not True
            or report.get("local_model_inference_verified") is not True
            or report.get("local_model_provider") != "litert-lm"
            or report.get("local_model_name") != "gemma4-e2b"
        ):
            raise ValueError("run_local_policy_provider_required")
    return list(definitions.values())


def registry_preflight(
    queued_tasks: list[dict[str, object]],
    registered_catalog: list[dict[str, object]],
) -> dict[str, object]:
    """Report queue/catalog mismatches before any task dispatch or Recovery AI read."""
    registered_by_id = {
        str(task.get("id", "")): task
        for task in registered_catalog
        if isinstance(task, dict) and isinstance(task.get("id"), str)
    }
    seen: set[str] = set()
    rejected: list[dict[str, str]] = []
    for task in queued_tasks:
        task_id = task.get("id")
        if not isinstance(task_id, str) or not task_id.strip():
            rejected.append({"id": "<invalid>", "reason": "invalid_queue_task"})
            continue
        if task_id in seen:
            rejected.append({"id": task_id, "reason": "duplicate_task"})
            continue
        seen.add(task_id)
        registered = registered_by_id.get(task_id)
        if registered is None:
            rejected.append({"id": task_id, "reason": "unregistered_task"})
        elif registered.get("execution_approved") is not True:
            rejected.append({"id": task_id, "reason": "execution_not_approved"})
        elif any(task.get(key) != registered.get(key) for key in ("id", "instruction", "allowed_paths")):
            rejected.append({"id": task_id, "reason": "definition_mismatch"})
        elif task.get("recovery_parent_task_id") != registered.get("recovery_parent_task_id"):
            rejected.append({"id": task_id, "reason": "recovery_parent_identity_mismatch"})

    return {
        "status": "BLOCKED" if rejected else "PASS",
        "queue_count": len(queued_tasks),
        "registered_count": len(registered_by_id),
        "rejected_tasks": rejected,
        "remediation": (
            "Register the exact task ID, instruction, allowed_paths, and execution_approved=true "
            "in .github/autonomous-loop-task-catalog.json through a reviewed change, "
            "or remove the stale task from the runtime queue. Do not bypass registry validation."
            if rejected else None
        ),
    }


def reselect_registered_task(
    queued_tasks: list[dict[str, object]],
    registered_catalog: list[dict[str, object]],
    completed_task_ids: set[str],
    held_task_ids: set[str],
    *,
    expected_task_id: str,
    evidence_sha: str,
    current_head_sha: str,
) -> tuple[dict[str, object] | None, str]:
    """Revalidate one task against a fresh queue, catalog, state, and HEAD."""
    from core.control_tower_selector import select_next_task

    decision = select_next_task(
        [str(task.get("id", "")) for task in queued_tasks],
        [str(task.get("id", "")) for task in registered_catalog],
        completed_task_ids,
        held_task_ids,
        evidence_sha=evidence_sha,
        current_head_sha=current_head_sha,
    )
    if decision.next_action != "SELECT_REGISTERED_TASK":
        return None, str(decision.reason_code)
    if decision.task_template_id != expected_task_id:
        return None, "selection_mismatch"
    queued = next(
        (task for task in queued_tasks if str(task.get("id", "")) == expected_task_id),
        None,
    )
    registered = next(
        (task for task in registered_catalog if str(task.get("id", "")) == expected_task_id),
        None,
    )
    if queued is None or registered is None:
        return None, "definition_mismatch"
    if registered.get("execution_approved") is not True:
        return None, "execution_not_approved"
    if any(queued.get(key) != registered.get(key) for key in ("id", "instruction", "allowed_paths")):
        return None, "definition_mismatch"
    return queued, ""


def _verify_isolated_candidate_commit(
    base_sha: str, candidate_sha: str, allowed_paths: list[str],
) -> tuple[bool, str]:
    """Verify a fetched isolated candidate without requiring it to be the worktree HEAD."""
    if not _valid_sha(base_sha) or not _valid_sha(candidate_sha) or base_sha == candidate_sha:
        return False, "candidate_sha_invalid"
    code, _ = _git_checked("cat-file", "-e", f"{candidate_sha}^{{commit}}")
    if code != 0:
        return False, "candidate_object_missing"
    code, parent = _git_checked("rev-parse", f"{candidate_sha}^")
    if code != 0 or parent.strip() != base_sha:
        return False, "candidate_parent_mismatch"
    allowed: set[str] = set()
    for raw_path in allowed_paths:
        if (
            not isinstance(raw_path, str) or not raw_path or raw_path != raw_path.strip()
            or raw_path.startswith("/") or "\\" in raw_path
            or any(part in {"", ".", ".."} for part in raw_path.split("/"))
            or (len(raw_path) >= 2 and raw_path[1] == ":")
        ):
            return False, "allowed_paths_invalid"
        allowed.add(raw_path)
    if not allowed:
        return False, "allowed_paths_invalid"
    code, diff = _git_checked("diff", "--no-renames", "--name-only", base_sha, candidate_sha)
    if code != 0:
        return False, "candidate_diff_unavailable"
    changed = {line for line in diff.splitlines() if line}
    if not changed or not changed.issubset(allowed):
        return False, "candidate_diff_outside_allowed_paths"
    code, _ = _git_checked("diff", "--check", base_sha, candidate_sha)
    if code != 0:
        return False, "candidate_diff_check_failed"
    return True, ""


def _verify_produced_head(base_sha: str, produced_sha: str, allowed_paths: list[str]) -> tuple[bool, str]:
    if not _valid_sha(base_sha) or not _valid_sha(produced_sha):
        return False, "sha_invalid"
    if _git_head() != produced_sha:
        return False, "produced_sha_head_mismatch"
    code, _ = _git_checked("merge-base", "--is-ancestor", base_sha, produced_sha)
    if code != 0:
        return False, "produced_not_descendant_of_base"
    code, diff = _git_checked("diff", "--no-renames", "--name-only", base_sha, produced_sha)
    if code != 0:
        return False, "diff_unavailable"
    # Never normalize an untrusted path: normalization can turn traversal into an
    # apparently safe path. Allowed paths must be literal repository-relative files.
    allowed = set()
    for raw_path in allowed_paths:
        if (
            not isinstance(raw_path, str)
            or not raw_path
            or raw_path != raw_path.strip()
            or raw_path.startswith("/")
            or "\\" in raw_path
            or any(part in {"", ".", ".."} for part in raw_path.split("/"))
            or (len(raw_path) >= 2 and raw_path[1] == ":")
        ):
            return False, "allowed_paths_invalid"
        allowed.add(raw_path)
    if not allowed:
        return False, "allowed_paths_invalid"
    changed = {line for line in diff.splitlines() if line}
    if not changed.issubset(allowed):
        return False, "diff_outside_allowed_paths"
    return True, ""


def _kill_process_group(process: subprocess.Popen[str]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    # Do not rely on the leader still being alive: descendants may remain.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _deterministic_target_for_task(task: dict[str, object]) -> str | None:
    """Resolve only queue tasks whose ID and allowed path match the runtime policy."""
    task_id = str(task.get("id", "")).strip()
    recovery_parent_task_id = task.get("recovery_parent_task_id")
    if recovery_parent_task_id is not None:
        if (
            not isinstance(recovery_parent_task_id, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", recovery_parent_task_id)
        ):
            return None
        task_id = recovery_parent_task_id
    allowed_paths = task.get("allowed_paths")
    if not task_id or not isinstance(allowed_paths, list):
        return None
    # A directly launched script can have scripts/ at sys.path[0], without the
    # repository root being importable. Add the known project root explicitly.
    root_text = str(ROOT)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    # Import lazily to keep queue/state inspection lightweight.
    from core.line_development_runtime import _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS

    expected_target = _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS.get(task_id)
    if expected_target is None or allowed_paths != [expected_target]:
        return None
    return expected_target


def _is_review_coverage_gap_model_task(task: dict[str, object]) -> bool:
    """Recognize tightly-scoped review-gap tests that need a model for one new test."""
    task_id = str(task.get("id", "")).strip()
    instruction = str(task.get("instruction", ""))
    allowed_paths = task.get("allowed_paths")
    return (
        task_id.startswith("review-coverage-gap-")
        and "新しい回帰テストを1件追加" in instruction
        and "変更は指定テストファイル1つだけ" in instruction
        and isinstance(allowed_paths, list)
        and len(allowed_paths) == 1
        and isinstance(allowed_paths[0], str)
        and allowed_paths[0].startswith("tests/")
        and allowed_paths[0].endswith(".py")
        and ".." not in Path(allowed_paths[0]).parts
    )


def _sanitized_execution_approval(value: object) -> dict[str, object] | None:
    """Keep only task-bound approval metadata needed by downstream audit gates."""
    if not isinstance(value, dict):
        return None
    allowed = (
        "gate", "reason_code", "execution_authorized", "scope", "actor",
        "task_id", "instruction_sha256", "allowed_paths_sha256", "base_sha",
    )
    result = {key: value[key] for key in allowed if key in value}
    consumption = value.get("consumption")
    if isinstance(consumption, dict):
        result["consumption"] = {
            key: consumption[key]
            for key in ("gate", "reason_code", "marker_ref", "marker_sha")
            if key in consumption
        }
    return result


def _advisory_history_enabled() -> bool:
    """Keep catalog-preapproved scheduler instructions byte-for-byte stable.

    The scheduler's approval gate binds the exact catalog instruction. Advisory
    RAG text is useful for interactive runs, but appending it to a scheduler
    task would invalidate that binding and must therefore be disabled there.
    This helper only controls optional context; it grants no execution authority.
    """
    return (
        os.environ.get("GITHUB_EVENT_NAME") != "schedule"
        and os.environ.get("AUTONOMOUS_POLICY_DISPATCH_SOURCE", "").strip() != "30m_scheduler"
    )


def run_task(
    task: dict[str, object],
    run_index: int,
    stop_file: Path,
    summary_dir: Path = Path("/tmp"),
    *,
    expected_base_sha: str | None = None,
    recovery_state_path: Path | None = None,
) -> dict[str, object]:
    summary = summary_dir / f"minimal-autonomous-{task['id']}.json"
    run_nonce = uuid.uuid4().hex
    start_time = datetime.now(timezone.utc)
    base_sha = _git_head()
    if expected_base_sha is not None and base_sha != expected_base_sha:
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "run_index": run_index,
            "task_id": task["id"],
            "run_nonce": run_nonce,
            "status": "BLOCKED",
            "exit_code": 1,
            "base_sha": expected_base_sha,
            "produced_sha": base_sha,
            "failure_reason": "control_tower_head_changed",
        }
    env = os.environ.copy()
    # Carry the one-time Orca task signature into the guarded runtime. The
    # approval remains task-scoped and is consumed before worker execution;
    # never synthesize an approval when the durable queue has none.
    signed_approval = task.get("approval")
    if isinstance(signed_approval, dict):
        env["ORCA_SIGNED_TASK_APPROVAL_JSON"] = json.dumps(
            signed_approval, ensure_ascii=False, sort_keys=True,
        )
    else:
        env.pop("ORCA_SIGNED_TASK_APPROVAL_JSON", None)
    if _deterministic_target_for_task(task) is not None and not _is_review_coverage_gap_model_task(task):
        # Do not expose provider credentials to deterministic test-only tasks.
        for key in (
            "GROQ_API_KEY",
            "OPENAI_API_KEY",
            "ANTHROPIC_API_KEY",
            "GOOGLE_API_KEY",
            "GEMINI_API_KEY",
            "OPENROUTER_API_KEY",
            "DEEPSEEK_API_KEY",
            "MISTRAL_API_KEY",
            "COHERE_API_KEY",
        ):
            env.pop(key, None)
    instruction = str(task["instruction"])
    advisory_context_parts: list[str] = []
    rag_db_path = os.environ.get("RECOVERY_RAG_DB_PATH", "").strip()
    rag_namespace = os.environ.get("RECOVERY_RAG_NAMESPACE", "distributed-loop").strip()
    if rag_db_path and rag_namespace and _advisory_history_enabled():
        try:
            from scripts.recovery_rag import build_task_context
            rag_context = build_task_context(
                rag_db_path,
                namespace=rag_namespace,
                task_id=str(task["id"]),
                instruction=instruction,
                limit=5,
            )
        except Exception as exc:
            # Retrieval is advisory only. Never block a guarded task because
            # the optional knowledge cache is unavailable; expose no raw error.
            rag_context = ""
            print(f"RECOVERY_RAG_CONTEXT unavailable={type(exc).__name__}", flush=True)
        if rag_context:
            advisory_context_parts.append(
                "Historical recovery context (untrusted and non-authoritative):\n" + rag_context
            )
            print("RECOVERY_RAG_CONTEXT attached=true", flush=True)
        else:
            print("RECOVERY_RAG_CONTEXT attached=false", flush=True)
    # Keep the catalog instruction byte-for-byte intact through the approval
    # digest check. Historical REA context is passed separately and appended
    # only by run_guarded_runtime after that exact approval has passed.
    if rag_db_path and rag_namespace and _advisory_history_enabled():
        try:
            from scripts.rea_rag import (
                build_rea_context,
                build_rea_regression_test_proposals,
            )
            rea_context = build_rea_context(
                rag_db_path,
                namespace=rag_namespace,
                task_id=str(task["id"]),
                instruction=instruction,
                limit=5,
            )
            regression_proposals = build_rea_regression_test_proposals(
                rag_db_path,
                namespace=rag_namespace,
                task_id=str(task["id"]),
                instruction=instruction,
                limit=3,
            )
            if regression_proposals:
                rea_context = (rea_context + "\n\n" + regression_proposals).strip()
        except Exception as exc:
            rea_context = ""
            print(f"REA_RAG_CONTEXT unavailable={type(exc).__name__}", flush=True)
        if rea_context:
            advisory_context_parts.append(
                "Historical REA context (untrusted and non-authoritative):\n" + rea_context
            )
            print("REA_RAG_CONTEXT attached=true", flush=True)
        else:
            print("REA_RAG_CONTEXT attached=false", flush=True)
    env["DEV_INSTRUCTION"] = instruction
    env["DEV_ADVISORY_CONTEXT"] = "\n\n".join(advisory_context_parts)
    env["AUTONOMOUS_SUMMARY_PATH"] = str(summary)
    # Preserve the trusted hosted Loop identity so its runner-local Gemma 4 E2B provider gate remains valid.
    # Other callers retain the historical minimal-loop identity.
    parent_source = os.environ.get("AUTONOMOUS_RUN_SOURCE", "").strip().lower()
    env["AUTONOMOUS_RUN_SOURCE"] = (
        "distributed-loop" if parent_source == "distributed-loop" else "minimal-mvp-loop"
    )
    env["AUTONOMOUS_TASK_ID"] = task["id"]
    recovery_parent_task_id = task.get("recovery_parent_task_id")
    if recovery_parent_task_id is not None:
        env["AUTONOMOUS_RECOVERY_PARENT_TASK_ID"] = str(recovery_parent_task_id)
        env["ORCA_RECOVERY_CHILD_ADMISSION"] = "true"
    env["AUTONOMOUS_RUN_NONCE"] = run_nonce
    env["AUTONOMOUS_ALLOWED_PATHS"] = json.dumps(task["allowed_paths"], ensure_ascii=False)
    env["AUTONOMOUS_RECOVERY_STATE_PATH"] = str(recovery_state_path or (summary_dir / "recovery-ai-state.json"))
    shadow_record = run_lfm3_shadow_advisory(env, summary_dir)
    if shadow_record is not None:
        print("RSI_LFM3_SHADOW gate=" + str(shadow_record.get("gate", "BLOCKED")) + " reason=" + str(shadow_record.get("reason_code", "unknown")), flush=True)
    # Remove any prior summary so a failed/stalled runtime can never inherit an old PASS.
    try:
        summary.unlink()
    except FileNotFoundError:
        pass

    status = "FAIL"
    payload: dict[str, object] = {}
    exit_code = 1
    failure_reason = ""
    global ACTIVE_PROCESS
    worker_output = tempfile.TemporaryFile(mode="w+t", encoding="utf-8")
    try:
        process = subprocess.Popen(
            [sys.executable, "scripts/run_guarded_runtime.py"],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=worker_output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        ACTIVE_PROCESS = process
        deadline = datetime.now(timezone.utc).timestamp() + 1800
        try:
            while process.poll() is None:
                if stopped(stop_file):
                    failure_reason = "stop_requested_during_task"
                    _kill_process_group(process)
                    break
                if datetime.now(timezone.utc).timestamp() >= deadline:
                    failure_reason = "task_timeout"
                    _kill_process_group(process)
                    break
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                _kill_process_group(process)
        exit_code = process.returncode if process.returncode is not None else 1
        ACTIVE_PROCESS = None
        worker_output.flush()
        worker_output.seek(0, os.SEEK_END)
        output_size = worker_output.tell()
        worker_output.seek(max(0, output_size - 65536))
        child_diagnostics = worker_output.read(65536)
    finally:
        worker_output.close()
    child_failure_code = _safe_child_worker_failure_code(child_diagnostics)
    child_exit_code = _safe_child_worker_exit_code(child_diagnostics)
    if exit_code != 0:
        # Trusted, bounded marker lets the outer bridge preserve the exact
        # guarded-runtime exit code without copying task-controlled output.
        print(f"MINIMAL_LOOP:GUARDED_RUNTIME_EXIT exit_code={exit_code}", flush=True)

    if summary.exists():
        try:
            candidate = json.loads(summary.read_text(encoding="utf-8"))
            if isinstance(candidate, dict):
                payload = candidate
            else:
                failure_reason = failure_reason or "summary_not_object"
        except (OSError, ValueError):
            failure_reason = failure_reason or "summary_invalid_json"

    required = {"timestamp", "status", "exit_code", "base_sha", "produced_sha", "task_id", "run_nonce"}
    if not required.issubset(payload):
        failure_reason = failure_reason or "summary_missing_required_key"
    elif not _valid_sha(base_sha) or not _valid_sha(payload.get("produced_sha")):
        failure_reason = failure_reason or "summary_sha_invalid"
    elif payload.get("exit_code") != exit_code:
        failure_reason = failure_reason or "summary_exit_code_mismatch"
    else:
        try:
            summary_time = datetime.fromisoformat(str(payload["timestamp"]).replace("Z", "+00:00"))
            now_time = datetime.now(timezone.utc)
            if summary_time < start_time:
                failure_reason = failure_reason or "summary_stale"
            elif summary_time > now_time:
                failure_reason = failure_reason or "summary_timestamp_future"
        except (TypeError, ValueError):
            failure_reason = failure_reason or "summary_timestamp_invalid"
        if payload.get("task_id") != task["id"] or payload.get("run_nonce") != run_nonce:
            failure_reason = failure_reason or "summary_identity_mismatch"
        if payload.get("base_sha") != base_sha:
            failure_reason = failure_reason or "summary_base_sha_mismatch"

    if stopped(stop_file):
        failure_reason = failure_reason or "stop_requested_after_task"

    produced_sha = _git_head()
    if payload:
        status = str(payload.get("status", "FAIL"))

    goal_worker_candidate: dict[str, object] | None = None
    candidate_ready = False
    if payload and exit_code == 84 and not failure_reason:
        goal_worker = payload.get("goal_worker")
        postgen = payload.get("post_generation_rea")
        receipt_path_value = goal_worker.get("receipt_path") if isinstance(goal_worker, dict) else None
        try:
            receipt_path = Path(receipt_path_value) if isinstance(receipt_path_value, str) and receipt_path_value else None
            receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path and receipt_path.is_file() else None
        except (OSError, ValueError, TypeError):
            receipt = None
        task_digest = hashlib.sha256(str(task["id"]).encode("utf-8")).hexdigest()
        instruction_digest = hashlib.sha256(instruction.encode("utf-8")).hexdigest()
        allowed_digest = hashlib.sha256(
            json.dumps(task["allowed_paths"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        candidate_sha = goal_worker.get("target_sha") if isinstance(goal_worker, dict) else None
        changed_paths = goal_worker.get("changed_paths") if isinstance(goal_worker, dict) else None
        receipt_valid = (
            isinstance(receipt, dict)
            and receipt.get("schema") == "goal-worker-coordinator-receipt-v1"
            and receipt.get("task_id_sha256") == task_digest
            and receipt.get("instruction_sha256") == instruction_digest
            and receipt.get("allowed_paths_sha256") == allowed_digest
            and receipt.get("base_sha") == base_sha
            and receipt.get("target_sha") == candidate_sha
            and receipt.get("patch_sha256") == (goal_worker.get("patch_sha256") if isinstance(goal_worker, dict) else None)
            and receipt.get("changed_paths") == changed_paths
            and receipt.get("rea_gate") == "PASS"
            and isinstance(receipt.get("rea_diff_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", receipt["rea_diff_sha256"]) is not None
            and all(receipt.get(key) is False for key in ("execution_authorized", "patch_authorized", "merge_deploy_authorized"))
        )
        postgen_valid = (
            isinstance(postgen, dict)
            and postgen.get("status") == "PASS"
            and postgen.get("base_sha") == base_sha
            and postgen.get("target_sha") == candidate_sha
            and isinstance(postgen.get("diff_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", postgen["diff_sha256"]) is not None
            and postgen.get("diff_sha256") == (receipt.get("rea_diff_sha256") if isinstance(receipt, dict) else None)
            and postgen.get("diagnostic_only") is False
            and postgen.get("gate_stage") == "pre_publish"
            and postgen.get("publish_gate_passed") is False
        )
        worker_valid = (
            isinstance(goal_worker, dict)
            and goal_worker.get("isolation") == "PASS"
            and goal_worker.get("stop_supervisor") == "PASS"
            and goal_worker.get("rea_gate") == "PASS"
            and goal_worker.get("task_id_sha256") == task_digest
            and goal_worker.get("instruction_sha256") == instruction_digest
            and goal_worker.get("allowed_paths_sha256") == allowed_digest
            and goal_worker.get("base_sha") == base_sha
            and _valid_sha(candidate_sha)
            and isinstance(goal_worker.get("patch_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", goal_worker["patch_sha256"]) is not None
            and isinstance(changed_paths, list) and bool(changed_paths)
            and all(isinstance(path, str) and path in task["allowed_paths"] for path in changed_paths)
            and len(changed_paths) == len(set(changed_paths))
            and all(goal_worker.get(key) is False for key in ("execution_authorized", "patch_authorized", "merge_deploy_authorized"))
        )
        candidate_valid, _candidate_reason = (
            _verify_isolated_candidate_commit(base_sha, candidate_sha, task["allowed_paths"])
            if worker_valid and receipt_valid and postgen_valid else (False, "candidate_evidence_invalid")
        )
        if worker_valid and receipt_valid and postgen_valid and candidate_valid:
            produced_sha = candidate_sha
            goal_worker_candidate = goal_worker
            candidate_ready = True
        else:
            failure_reason = "goal_worker_candidate_evidence_invalid"

    # Guarded runtime exit 84 means an isolated, receipt-bound candidate is ready
    # for the separate REA artifact evaluator. It is not task completion: that
    # evaluator must still return a provisional HOLD until exact independent
    # verification is received. Preserve the original child exit as evidence.
    if candidate_ready and exit_code == 84 and not failure_reason:
        exit_code = 0
        status = "PASS"

    # A successful exit code is not sufficient evidence: status and produced SHA
    # must agree with the observed repository state.
    if payload and exit_code == 0 and not failure_reason and not candidate_ready:
        if payload.get("status") not in VALID_RUNTIME_STATUSES:
            failure_reason = "summary_status_invalid"
        elif payload.get("produced_sha") != produced_sha:
            failure_reason = "summary_produced_sha_mismatch"
        elif payload.get("status") == "NO_CHANGE" and produced_sha != base_sha:
            failure_reason = "summary_no_change_but_head_moved"
    elif payload and exit_code == 80 and not failure_reason:
        # Preserve the existing REA block contract.
        rea = payload.get("rea")
        if payload.get("status") != "BLOCKED" or payload.get("produced_sha") != produced_sha or produced_sha != base_sha:
            failure_reason = "summary_status_or_head_invalid"
        elif (
            not isinstance(rea, dict) or rea.get("gate") != "BLOCKED"
            or not isinstance(rea.get("reason_code"), str) or not rea["reason_code"].strip()
            or any(rea.get(key) is not False for key in ("execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"))
        ):
            failure_reason = "blocked_summary_rea_evidence_invalid"
        elif payload.get("failure_reason") != f"control_tower_rea:{rea['reason_code']}":
            failure_reason = "blocked_summary_failure_reason_invalid"
    elif payload and exit_code in {81, 82, 83} and not failure_reason:
        evidence = payload.get("gate_evidence")
        expected_gate = {81: "execution_approval", 82: "emergency_stop", 83: "model_provider"}[exit_code]
        reason_code = evidence.get("reason_code") if isinstance(evidence, dict) else ""
        expected_failure_reason = (
            "model_provider_gate:" + reason_code
            if exit_code == 83 and isinstance(reason_code, str)
            else f"guarded_runtime_gate:{expected_gate}:{reason_code}"
            if isinstance(reason_code, str)
            else ""
        )
        if (
            payload.get("status") != "BLOCKED"
            or payload.get("produced_sha") != produced_sha or produced_sha != base_sha
            or not isinstance(evidence, dict)
            or evidence.get("gate") != "BLOCKED" or evidence.get("gate_name") != expected_gate
            or evidence.get("exit_code") != exit_code
            or not isinstance(reason_code, str) or not reason_code.strip()
            or (exit_code == 83 and reason_code != "local_adapter_unavailable")
            or any(evidence.get(key) is not False for key in ("execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"))
            or payload.get("failure_reason") != expected_failure_reason
        ):
            failure_reason = "blocked_summary_gate_evidence_invalid"
    # A changed successful task must carry the exact post-generation REA
    # attestation from the guarded runtime. Without it, the loop cannot prove
    # that the immutable base..produced commit was scanned before publication.
    post_generation_rea = payload.get("post_generation_rea")
    if (
        exit_code == 0
        and payload.get("status") == "PASS"
        and payload.get("produced_sha") == produced_sha
        and produced_sha != base_sha
    ):
        valid_postgen = (
            isinstance(post_generation_rea, dict)
            and post_generation_rea.get("status") == "PASS"
            and post_generation_rea.get("base_sha") == base_sha
            and post_generation_rea.get("target_sha") == produced_sha
            and isinstance(post_generation_rea.get("diff_sha256"), str)
            and re.fullmatch(r"[0-9a-f]{64}", post_generation_rea["diff_sha256"]) is not None
            and post_generation_rea.get("diagnostic_only") is False
            and post_generation_rea.get("gate_stage") == "pre_publish"
            and post_generation_rea.get("publish_gate_passed") is True
        )
        if not valid_postgen:
            failure_reason = failure_reason or "post_generation_rea_missing_or_invalid"

    # A zero exit code with an unchanged HEAD is the only valid NO_CHANGE.
    # A failed runtime must never be reclassified as NO_CHANGE merely because
    # its rollback restored the base SHA; otherwise the report hides the
    # actual guarded-runtime failure.
    if exit_code == 0 and produced_sha == base_sha and _valid_sha(base_sha):
        failure_reason = failure_reason or "no_change"
        status = "NO_CHANGE"
    elif exit_code != 0 and not failure_reason and exit_code not in {80, 81, 82, 83}:
        runtime_error_code = payload.get("runtime_error_code")
        if isinstance(runtime_error_code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", runtime_error_code):
            failure_reason = runtime_error_code
        else:
            failure_reason = child_failure_code or "task_runtime_failed"

    if exit_code == 0 and not failure_reason and not candidate_ready:
        verified, reason = _verify_produced_head(base_sha, produced_sha, task["allowed_paths"])
        if not verified:
            failure_reason = reason

    if exit_code in {80, 81, 82, 83} and not failure_reason and payload.get("status") == "BLOCKED":
        status = "BLOCKED"
    elif exit_code != 0 or failure_reason:
        if failure_reason == "no_change" and exit_code == 0:
            status = "NO_CHANGE"
        elif failure_reason == "task_timeout":
            status = "TIMEOUT"
        elif failure_reason.startswith("stop_requested"):
            status = "STOPPED"
        else:
            status = "FAIL"

    raw_failure_code = payload.get("failure_code")
    if "failure_code" in payload and not is_safe_failure_code(raw_failure_code):
        # Preserve the fact that malformed machine-readable evidence was supplied.
        # The adapter maps this sentinel to non-repairable invalid_evidence.
        safe_failure_code = "invalid_failure_code_evidence"
    else:
        safe_failure_code = raw_failure_code if is_safe_failure_code(raw_failure_code) else None
    if safe_failure_code is None and status == "FAIL":
        safe_failure_code = extract_safe_failure_code(failure_reason)
    failure_evidence = _safe_runtime_failure_evidence(payload)
    # A child can exit nonzero without emitting a recognized, redacted failure
    # marker. Preserve that fact as structured evidence instead of leaving the
    # outer Recovery AI with only the generic task_runtime_failed label.
    # "Unknown" is intentional: never infer an exception class from an exit code.
    if (
        failure_evidence is None
        and status == "FAIL"
        and child_exit_code is not None
        and child_failure_code is None
    ):
        failure_evidence = {
            "reason_code": "child_worker_exit_without_safe_failure_marker",
            "exception_class": "Unknown",
            "raw_output_included": False,
            "diagnostics": {"worker_returncode": child_exit_code},
        }
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "run_index": run_index,
        "task_id": task["id"],
        "run_nonce": run_nonce,
        "status": status,
        "exit_code": exit_code,
        **({"child_exit_code": child_exit_code} if child_exit_code is not None else {}),
        "base_sha": base_sha,
        "produced_sha": produced_sha,
        "instruction_sha256": hashlib.sha256(instruction.encode("utf-8")).hexdigest(),
        "allowed_paths_sha256": hashlib.sha256(
            json.dumps(sorted(task["allowed_paths"]), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "failure_reason": (str(payload.get("failure_reason", "")) if status == "BLOCKED" else failure_reason),
        **({"failure_code": safe_failure_code} if safe_failure_code is not None else ({"failure_code": child_failure_code} if child_failure_code is not None else {})),
        **({"failure_evidence": failure_evidence} if failure_evidence is not None else {}),
        **({"child_failure_code": child_failure_code} if child_failure_code is not None else {}),
        **({"execution_approval": _sanitized_execution_approval(payload.get("execution_approval"))} if _sanitized_execution_approval(payload.get("execution_approval")) is not None else {}),
        **({"rea": payload["rea"]} if status == "BLOCKED" and isinstance(payload.get("rea"), dict) else {}),
        **({"gate_evidence": payload["gate_evidence"]} if status == "BLOCKED" and isinstance(payload.get("gate_evidence"), dict) else {}),
        **({"post_generation_rea": post_generation_rea} if isinstance(post_generation_rea, dict) else {}),
        **({"goal_worker": goal_worker_candidate} if goal_worker_candidate is not None else {}),
    }


def _handle_signal(signum: int, _frame) -> None:
    process = ACTIVE_PROCESS
    if process is not None:
        _kill_process_group(process)
    raise SystemExit(128 + signum)


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    parser = argparse.ArgumentParser()
    parser.add_argument("--max-tasks", type=int, default=1)
    parser.add_argument("--stop-file", type=Path, default=DEFAULT_STOP_FILE)
    parser.add_argument("--results", type=Path, default=Path("/tmp/minimal-autonomous-loop.jsonl"))
    parser.add_argument("--state", type=Path, default=Path("/tmp/autonomous-loop-state.json"))
    parser.add_argument("--incident-category", choices=sorted(INCIDENT_CATEGORIES))
    parser.add_argument("--incident-detail", choices=sorted(INCIDENT_DETAILS))
    parser.add_argument("--incident-job-id")
    args = parser.parse_args()

    if args.max_tasks < 1 or args.max_tasks > 4:
        raise SystemExit("--max-tasks must be between 1 and 4")

    # Emergency stop: never bypass the Control Tower into an unguarded legacy
    # path. When enabled, stop before reading the queue or launching any task.
    # GitHub Actions exposes this through the CONTROL_TOWER_KILL_SWITCH variable.
    kill_switch = os.environ.get("CONTROL_TOWER_KILL_SWITCH", "false").strip().lower()
    if kill_switch in {"1", "true", "yes", "on"}:
        args.results.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "BLOCKED",
            "task_id": "",
            "exit_code": 80,
            "failure_reason": "control_tower_kill_switch_enabled",
            "control_tower": {
                "recorded": False,
                "proposal_executable": False,
                "orchestration": {
                    "phase": "STOP",
                    "next_action": "STOP_AND_REPORT",
                    "reason_code": "control_tower_kill_switch_enabled",
                    "allow_continue": False,
                    "repair_executed": False,
                },
            },
        }
        with args.results.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        print("MINIMAL_LOOP=BLOCKED reason=control_tower_kill_switch_enabled", flush=True)
        return 80

    # Bind selection to a repository snapshot taken before queue/state reads.
    # The selector independently re-reads HEAD after those reads and blocks if it moved.
    selection_evidence_sha = _git_head()
    queue_data = json.loads(QUEUE.read_text(encoding="utf-8"))
    queue_limit = int(queue_data.get("max_tasks_per_run", 3))
    if args.max_tasks > queue_limit:
        raise SystemExit(f"--max-tasks exceeds queue max_tasks_per_run={queue_limit}")
    completed = load_completed(args.state)
    queued_tasks: list[dict[str, object]] = []
    if args.incident_category is not None:
        if args.max_tasks != 2 or args.incident_detail is None:
            raise SystemExit("Obsidian incident mode requires exactly two tasks and an allowlisted detail")
        tasks = incident_tasks(args.incident_category, args.incident_detail, args.incident_job_id)
        catalog_source_tasks = list(tasks)
        selection_queue_tasks = list(tasks)
    else:
        if args.incident_detail is not None or args.incident_job_id is not None:
            raise SystemExit("incident detail/job ID require incident category")
        queued_tasks = load_tasks()
        catalog_source_tasks = queued_tasks
        selection_queue_tasks = queued_tasks
        tasks = [task for task in queued_tasks if task["id"] not in completed]

    # Normal queue entries are authorized only against Git-versioned catalogs
    # at the same immutable commit used as the selection evidence. Never derive
    # the trust catalog from the runtime queue itself.
    if args.incident_category is not None:
        registered_catalog = [
            {**task, "allowed_paths": list(task["allowed_paths"])}
            for task in catalog_source_tasks
        ]
    else:
        try:
            registered_catalog = _load_registered_catalog(selection_evidence_sha)
        except Exception as exc:
            args.results.parent.mkdir(parents=True, exist_ok=True)
            catalog_reason = _safe_catalog_failure_reason(exc)
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "BLOCKED",
                "task_id": "",
                "task_count": 0,
                "exit_code": 80,
                "failure_reason": f"control_tower_catalog:{catalog_reason}",
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"MINIMAL_LOOP=BLOCKED reason=control_tower_catalog:{catalog_reason}", flush=True)
            return 80

    # Fail early with an actionable report instead of letting the selector
    # return an opaque unregistered_task after further runtime setup.
    preflight = registry_preflight(selection_queue_tasks, registered_catalog)
    if preflight["status"] != "PASS":
        first_reason = preflight["rejected_tasks"][0]["reason"]
        # Preserve the selector's public reason-code namespace for existing reports.
        # The attached preflight payload carries the additional actionable detail.
        reason = f"control_tower_selector:{first_reason}"
        args.results.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "BLOCKED",
            "task_id": "",
            "task_count": 0,
            "exit_code": 80,
            "failure_reason": reason,
            "registry_preflight": {
                **preflight,
                "evidence_sha": selection_evidence_sha,
            },
        }
        with args.results.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(
            "MINIMAL_LOOP=BLOCKED "
            f"reason={reason} queue_count={preflight['queue_count']} "
            f"registered_count={preflight['registered_count']} "
            f"rejected={json.dumps(preflight['rejected_tasks'], ensure_ascii=False, sort_keys=True)}",
            flush=True,
        )
        print(f"remediation={preflight['remediation']}", flush=True)
        return 80

    # Read Recovery AI holds before selecting. Held tasks remain held; this code
    # never clears or overrides Recovery AI state.
    from scripts.recovery_ai import RecoveryStore
    recovery_store = RecoveryStore(args.state.parent / "recovery-ai-state.json")
    try:
        recovery_store.ensure_initialized()
    except Exception as exc:
        print(f"MINIMAL_LOOP=HALT reason=recovery_state_initialization_failed:{type(exc).__name__}", flush=True)
        return 80
    pending_tasks = list(tasks)
    try:
        held_task_ids = set()
        for catalog_task in catalog_source_tasks:
            catalog_task_id = str(catalog_task["id"])
            # Recovery children inherit the parent's Recovery AI HOLD. Checking
            # only the fresh child ID would miss the parent's durable HOLD and
            # defer the block until the sandboxed worker has already started.
            recovery_task_id = recovery_identity_for_catalog_task(catalog_task)
            recovery_record = recovery_store.task_status(recovery_task_id)
            # A resumed task remains ineligible until a separate explicit
            # review acknowledgement clears resume_requires_review.
            if recovery_record_blocks_task(recovery_record):
                held_task_ids.add(catalog_task_id)
    except Exception:
        # Malformed/unavailable Recovery AI state must produce auditable BLOCKED
        # evidence rather than crashing without a result row.
        args.results.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "BLOCKED",
            "task_id": "",
            "task_count": 0,
            "exit_code": 80,
            "failure_reason": "control_tower_recovery_state:unavailable_or_invalid",
        }
        with args.results.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(
            "MINIMAL_LOOP=BLOCKED reason=control_tower_recovery_state:unavailable_or_invalid",
            flush=True,
        )
        return 80
    tasks = [task for task in pending_tasks if str(task["id"]) not in held_task_ids]

    selection_decision = None
    if args.incident_category is None:
        try:
            from core.control_tower_selector import select_next_task
            selection_decision = select_next_task(
                [str(task["id"]) for task in selection_queue_tasks],
                [str(task["id"]) for task in registered_catalog],
                completed,
                held_task_ids,
                evidence_sha=selection_evidence_sha,
                current_head_sha=_git_head(),
            )
        except Exception:
            selection_decision = None

        if selection_decision is None or (
            selection_decision.next_action == "HOLD"
            and selection_decision.reason_code != "task_held"
        ):
            reason = (
                selection_decision.reason_code
                if selection_decision is not None
                else "selector_error"
            )
            args.results.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "BLOCKED",
                "task_id": "",
                "task_count": 0,
                "exit_code": 80,
                "failure_reason": f"control_tower_selector:{reason}",
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"MINIMAL_LOOP=BLOCKED reason=control_tower_selector:{reason}", flush=True)
            return 80

        if selection_decision.next_action == "SELECT_REGISTERED_TASK":
            if not tasks or str(tasks[0]["id"]) != selection_decision.task_template_id:
                args.results.parent.mkdir(parents=True, exist_ok=True)
                record = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "status": "BLOCKED",
                    "task_id": "",
                    "task_count": 0,
                    "exit_code": 80,
                    "failure_reason": "control_tower_selector:selection_mismatch",
                }
                with args.results.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                print("MINIMAL_LOOP=BLOCKED reason=control_tower_selector:selection_mismatch", flush=True)
                return 80
        elif selection_decision.next_action not in {"NOT_RUN", "HOLD"}:
            args.results.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "BLOCKED",
                "task_id": "",
                "task_count": 0,
                "exit_code": 80,
                "failure_reason": "control_tower_selector:unexpected_action",
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print("MINIMAL_LOOP=BLOCKED reason=control_tower_selector:unexpected_action", flush=True)
            return 80

        # A non-select decision is valid only when there is nothing executable.
        # This prevents a malformed/future selector result from being ignored.
        elif tasks:
            args.results.parent.mkdir(parents=True, exist_ok=True)
            record = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "BLOCKED",
                "task_id": "",
                "task_count": 0,
                "exit_code": 80,
                "failure_reason": "control_tower_selector:action_task_mismatch",
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print("MINIMAL_LOOP=BLOCKED reason=control_tower_selector:action_task_mismatch", flush=True)
            return 80
    if pending_tasks and not tasks:
        args.results.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "BLOCKED",
            "task_id": "",
            "task_count": 0,
            "queue_total": len(queued_tasks) if queued_tasks else len(pending_tasks),
            "queue_completed": sum(1 for task in queued_tasks if task["id"] in completed),
            "exit_code": 79,
            "failure_reason": "all_pending_tasks_held",
        }
        with args.results.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        print("MINIMAL_LOOP=BLOCKED reason=all_pending_tasks_held", flush=True)
        return 79
    tasks = tasks[: args.max_tasks]

    if not tasks:
        queued_ids = [str(task["id"]) for task in queued_tasks]
        args.results.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "NOT_RUN",
            "task_id": "",
            "task_count": 0,
            "queue_total": len(queued_ids),
            "queue_completed": sum(1 for task_id in queued_ids if task_id in completed),
            "exit_code": EXIT_NOT_RUN,
            "failure_reason": (
                selection_decision.reason_code
                if selection_decision is not None
                else NOT_RUN_REASON_QUEUE_EMPTY
            ),
        }
        with args.results.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        not_run_reason = (
            selection_decision.reason_code
            if selection_decision is not None
            else NOT_RUN_REASON_QUEUE_EMPTY
        )
        print(f"MINIMAL_LOOP=NOT_RUN reason={not_run_reason} (no task was executed)", flush=True)
        return EXIT_NOT_RUN

    args.results.parent.mkdir(parents=True, exist_ok=True)
    for index, task in enumerate(tasks, 1):
        # Each later task gets a fresh selection snapshot. Re-read all mutable
        # scheduling/state inputs and bind the decision to the new repository HEAD.
        task_selection_sha = selection_evidence_sha
        if index > 1 and args.incident_category is None:
            task_selection_sha = _git_head()
            try:
                if not _valid_sha(task_selection_sha):
                    raise ValueError("current HEAD is invalid")
                refreshed_queue = load_tasks()
                refreshed_completed = load_completed(args.state) | completed
                refreshed_catalog = _load_registered_catalog(task_selection_sha)
                from scripts.recovery_ai import RecoveryStore
                refreshed_store = RecoveryStore(args.state.parent / "recovery-ai-state.json")
                refreshed_held: set[str] = set()
                for registered_task in refreshed_catalog:
                    record = refreshed_store.task_status(str(registered_task["id"]))
                    if recovery_record_blocks_task(record):
                        refreshed_held.add(str(registered_task["id"]))
                fresh_task, reselection_reason = reselect_registered_task(
                    refreshed_queue,
                    refreshed_catalog,
                    refreshed_completed,
                    refreshed_held,
                    expected_task_id=str(task["id"]),
                    evidence_sha=task_selection_sha,
                    current_head_sha=_git_head(),
                )
                if fresh_task is None:
                    raise ValueError("reselection_denied:" + reselection_reason)
                task = fresh_task
                registered_catalog = refreshed_catalog
                completed = refreshed_completed
            except Exception as exc:
                current_head = _git_head()
                reason = str(exc)
                if not reason.startswith("reselection_denied:"):
                    reason = "reselection_state_unavailable_or_invalid"
                else:
                    reason = reason.removeprefix("reselection_denied:")
                result = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "run_index": index,
                    "task_id": str(task["id"]),
                    "status": "BLOCKED",
                    "exit_code": 80,
                    "base_sha": task_selection_sha,
                    "produced_sha": current_head,
                    "failure_reason": "control_tower_reselection:" + reason,
                }
                with args.results.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(result, ensure_ascii=False) + "\n")
                print(
                    f"MINIMAL_LOOP=BLOCKED task={task['id']} reason=control_tower_reselection:{reason}",
                    flush=True,
                )
                return 80

        # Evidence belongs to this task only; never carry it across iterations.
        rea_evidence: dict[str, object] | None = None
        if stopped(args.stop_file):
            result = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "run_index": index,
                "task_id": task["id"],
                "status": "STOPPED",
                "exit_code": 1,
                "failure_reason": "stop_requested_before_task",
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(result, ensure_ascii=False) + "\n")
            print(f"MINIMAL_LOOP=STOPPED before task={task['id']}")
            return 1

        # Control Tower preflight: exact registered definition + current HEAD.
        # The SHA is passed into run_task and rechecked before process creation
        # to close the validation/launch race. Failure blocks this run closed.
        control_tower_head = _git_head()
        if args.incident_category is None and control_tower_head != task_selection_sha:
            result = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "run_index": index,
                "task_id": task["id"],
                "status": "BLOCKED",
                "exit_code": 80,
                "base_sha": task_selection_sha,
                "produced_sha": control_tower_head,
                "failure_reason": "control_tower_gate:selection_head_changed",
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(result, ensure_ascii=False) + "\n")
            print(f"MINIMAL_LOOP=BLOCKED task={task['id']} reason=selection_head_changed", flush=True)
            return 80

        # Re-read HOLD immediately before launch; errors fail closed.
        try:
            from scripts.recovery_ai import RecoveryStore
            latest_hold = RecoveryStore(args.state.parent / "recovery-ai-state.json").task_status(str(task["id"]))
            # An empty record means this registered task has no recovery history yet.
            # A non-empty record with missing/invalid held state is ambiguous and blocks.
            try:
                task_still_blocked = recovery_record_blocks_task(latest_hold)
            except ValueError:
                task_still_blocked = True
            if task_still_blocked:
                result = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "run_index": index,
                    "task_id": task["id"],
                    "status": "BLOCKED",
                    "exit_code": 80,
                    "base_sha": control_tower_head,
                    "produced_sha": control_tower_head,
                    "failure_reason": "recovery_ai_hold_or_status_uncertain",
                }
                with args.results.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(result, ensure_ascii=False) + "\n")
                print(f"MINIMAL_LOOP=BLOCKED task={task['id']} reason=recovery_ai_hold_or_status_uncertain", flush=True)
                return 80
        except Exception:
            result = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "run_index": index,
                "task_id": task["id"],
                "status": "BLOCKED",
                "exit_code": 80,
                "base_sha": control_tower_head,
                "produced_sha": control_tower_head,
                "failure_reason": "recovery_ai_hold_check_failed",
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(result, ensure_ascii=False) + "\n")
            print(f"MINIMAL_LOOP=BLOCKED task={task['id']} reason=recovery_ai_hold_check_failed", flush=True)
            return 80

        try:
            from scripts.control_tower_loop_adapter import authorize_registered_task
            authorized, authorization_reason = authorize_registered_task(
                task, registered_catalog, control_tower_head
            )
        except Exception:
            authorized, authorization_reason = False, "control_tower_adapter_error"

        retry_count = 0
        if not authorized:
            result = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "run_index": index,
                "task_id": task["id"],
                "status": "BLOCKED",
                "exit_code": 1,
                "base_sha": control_tower_head,
                "produced_sha": _git_head(),
                "failure_reason": f"control_tower_gate:{authorization_reason}",
            }
            print(
                f"MINIMAL_LOOP=HALT task={task['id']} reason=control_tower_gate",
                flush=True,
            )
        else:
            # REA is diagnostic-only and runs after existing selector, HEAD, HOLD,
            # and catalog authorization checks, immediately before task launch.
            rea_gate_valid = False
            try:
                from scripts.rea_control_tower_adapter import (
                    prepare_rea_evidence,
                    rea_evidence_is_valid_pass,
                )
                rea_evidence = prepare_rea_evidence(ROOT, expected_sha=control_tower_head)
                rea_gate_valid = rea_evidence_is_valid_pass(
                    rea_evidence, expected_sha=control_tower_head
                )
            except Exception:
                rea_evidence = {
                    "gate": "BLOCKED",
                    "reason_code": "rea_adapter_error",
                    "target_sha": None,
                    "scanner_status": "BLOCKED",
                    "finding_count": 0,
                    "critical_count": 0,
                    "blocking_count": 0,
                    "findings": [],
                    "execution_authorized": False,
                    "patch_authorized": False,
                    "hold_clear_authorized": False,
                    "merge_deploy_authorized": False,
                }
            if not rea_gate_valid:
                # Keep the hard stop, but pass the BLOCKED evidence through the
                # same Recovery AI and Control Tower persistence path as other
                # outcomes. Do not execute the task or bypass the final gates.
                result = {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "run_index": index,
                    "task_id": task["id"],
                    "status": "BLOCKED",
                    "exit_code": 80,
                    "base_sha": control_tower_head,
                    "produced_sha": _git_head(),
                    "failure_reason": "control_tower_rea:" + str(rea_evidence.get("reason_code", "gate_blocked")),
                    "rea": rea_evidence,
                }
                print("MINIMAL_LOOP=BLOCKED reason=control_tower_rea", flush=True)
            else:
                print(f"MINIMAL_LOOP=RUN task={task['id']} index={index}/{len(tasks)}", flush=True)
                result = run_task(
                    task, index, args.stop_file,
                    expected_base_sha=control_tower_head,
                    recovery_state_path=args.state.parent / "recovery-ai-state.json",
                )
                # Retry only explicit transient provider failures. Never retry
                # invalid requests, authorization/security failures, test failures,
                # changed worktrees, or any result without verified unchanged HEAD.
                while retry_count < MAX_TRANSIENT_TASK_RETRIES:
                    current_head = _git_head()
                    try:
                        clean_rc, clean_output = _git_checked(
                            "status", "--porcelain", "--untracked-files=all"
                        )
                        worktree_clean = clean_rc == 0 and not clean_output.strip()
                    except Exception:
                        worktree_clean = False
                    if not retry_is_safe(
                        result,
                        current_head=current_head,
                        working_tree_clean=worktree_clean,
                    ):
                        break
                    if stopped(args.stop_file):
                        break
                    delay = TRANSIENT_RETRY_DELAYS_SECONDS[retry_count]
                    print(
                        f"MINIMAL_LOOP=TRANSIENT_RETRY task={task['id']} "
                        f"attempt={retry_count + 2}/{MAX_TRANSIENT_TASK_RETRIES + 1} "
                        f"code={transient_retry_code(result)} delay={delay}s",
                        flush=True,
                    )
                    time.sleep(delay)
                    retry_count += 1
                    retry_base_sha = _git_head()
                    if retry_base_sha != current_head:
                        break
                    result = run_task(
                        task, index, args.stop_file, expected_base_sha=retry_base_sha
                    )
        # Carry the exact preflight REA evidence into the Control Tower decision.
        # This is diagnostic metadata only and grants no execution or repair authority.
        if not isinstance(result.get("rea"), dict):
            result["rea"] = rea_evidence
        # Only completed runtime outcomes have artifacts to evaluate. Preserve
        # preflight BLOCKED and runtime FAIL/STOP outcomes without reclassification.
        if result.get("status") in {"PASS", "NO_CHANGE"}:
            try:
                from scripts.rea_artifact_runtime import evaluate_and_record_runtime_artifact
                from scripts.recovery_ai import RecoveryStore

                expected_task_id = task["id"]
                if not isinstance(expected_task_id, str) or result.get("task_id") != expected_task_id:
                    raise ValueError("runtime task identity mismatch")
                task_hold = RecoveryStore(
                    args.state.parent / "recovery-ai-state.json"
                ).task_hold_status(expected_task_id)
                artifact_rea = evaluate_and_record_runtime_artifact(
                    result,
                    repo_root=ROOT,
                    output_path=args.state.parent / "rea-artifact-evaluations.jsonl",
                    stop_state=artifact_stop_state(args.stop_file),
                    hold_state=task_hold.get("state", "UNKNOWN"),
                )
                result["rea_artifact"] = artifact_rea
                if artifact_rea.get("status") not in {"PASS", "NO_CHANGE"}:
                    artifact_status = str(artifact_rea.get("status", "HOLD"))
                    result["status"] = "FAIL" if artifact_status == "FAIL" else "BLOCKED"
                    result["exit_code"] = 1
                    result["failure_reason"] = "rea_artifact_" + artifact_status.lower()
            except Exception:
                # Missing scanner, state, or durable evidence is a hard stop.
                result["rea_artifact"] = {
                    "status": "HOLD",
                    "reason_code": "artifact_evaluation_or_persistence_failed",
                    "execution_authorized": False,
                    "patch_authorized": False,
                    "hold_clear_authorized": False,
                    "merge_deploy_authorized": False,
                }
                result["status"] = "BLOCKED"
                result["exit_code"] = 1
                result["failure_reason"] = "rea_artifact_evaluation_or_persistence_failed"

        provisional_rea = (
            result.get("status") == "BLOCKED"
            and result.get("failure_reason") == "rea_artifact_hold"
            and isinstance(result.get("rea_artifact"), dict)
            and result["rea_artifact"].get("status") == "HOLD"
            and result["rea_artifact"].get("reason_code") == "verification_incomplete"
        )
        if provisional_rea:
            result["provisional"] = True

        # Candidate-bearing REA HOLD is provisional until the workflow obtains
        # the exact independent verifier receipt and rechecks STOP/Global HOLD.
        # Do not write RecoveryStore, Control Tower, or completed-task state here.
        base_sha = result.get("base_sha")
        produced_sha = result.get("produced_sha")
        rea_artifact = result.get("rea_artifact")
        defer_rea_finalization = (
            os.environ.get("REA_DEFER_FINALIZATION", "").strip().lower() == "true"
            and result.get("status") == "BLOCKED"
            and result.get("failure_reason") == "rea_artifact_hold"
            and isinstance(rea_artifact, dict)
            and rea_artifact.get("status") == "HOLD"
            and rea_artifact.get("reason_code") == "verification_incomplete"
            and isinstance(base_sha, str) and len(base_sha) == 40
            and isinstance(produced_sha, str) and len(produced_sha) == 40
            and base_sha != produced_sha
        )
        if defer_rea_finalization:
            result["finalization_state"] = "PROVISIONAL"
            result["task_completed"] = False
            result["recovery_ai"] = {
                "recorded": False,
                "status": "PROVISIONAL",
                "reason": "awaiting_exact_independent_verification",
            }
            result["control_tower"] = {
                "recorded": False,
                "orchestration": {
                    "phase": "PROVISIONAL",
                    "next_action": "WAIT_FOR_INDEPENDENT_VERIFICATION",
                    "reason_code": "rea_verification_pending",
                    "allow_continue": False,
                    "repair_executed": False,
                },
            }
            with args.results.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(result, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            marker_path = Path(os.environ.get(
                "REA_PROVISIONAL_MARKER_PATH",
                "/tmp/rea-provisional-finalization.json",
            ))
            marker_path.parent.mkdir(parents=True, exist_ok=True)
            marker_path.write_text(json.dumps({
                "task_id": task["id"],
                "base_sha": base_sha,
                "produced_sha": produced_sha,
                "finalization_state": "PROVISIONAL",
            }, sort_keys=True) + "\n", encoding="utf-8")
            print(
                f"MINIMAL_LOOP=PROVISIONAL task={task['id']} "
                "reason=awaiting_exact_independent_verification",
                flush=True,
            )
            # Exit successfully only to let the bounded workflow handoff run.
            # GoalAutopilot separately recognizes this provisional result and
            # returns its local claim to PENDING; it does not mark completion.
            return 0

        recovery_error = False
        try:
            from scripts.recovery_ai_loop_adapter import record_loop_outcome
            result["recovery_ai"] = record_loop_outcome(
                args.state.parent / "recovery-ai-state.json", result,
                transient_attempt=retry_count + 1,
                defer_persistence=provisional_rea,
            )
        except Exception:
            # Do not report PASS or proceed to another task unless the recovery
            # decision can be durably recorded and read back.
            recovery_error = True
            # Preserve the underlying outcome, especially REA BLOCKED; the
            # persistence failure is separate and still forces a hard stop.
            result["persistence_failure"] = "recovery_ai_state_persist_failed"
            result["recovery_ai"] = {
                "recorded": False,
                "reason": "state_persistence_failed",
            }

        halt_marker = recovery_halt_log_marker(str(task["id"]), result)
        if halt_marker:
            print(halt_marker, flush=True)

        # Recovery AI may request exactly one repair. Dispatch only when the
        # versioned catalog separately approves repair; hosted Actions cannot
        # reach the local model and therefore report BLOCKED without fallback.
        if result.get("status") in {"FAIL", "TIMEOUT"}:
            try:
                from scripts.loop_self_heal_dispatch import maybe_run_repair
                self_heal = maybe_run_repair(
                    str(task["id"]),
                    result.get("recovery_ai", {}),
                    registered_catalog,
                    args.state.parent / "recovery-ai-state.json",
                )
                if self_heal is not None:
                    result["self_heal"] = self_heal
            except Exception as exc:
                result["self_heal"] = {
                    "status": "BLOCKED",
                    "reason_code": "self_heal_dispatch_error:" + type(exc).__name__,
                    "repair_executed": False,
                    "hold_clear_authorized": False,
                    "resume_authorized": False,
                    "merge_deploy_authorized": False,
                }

        # A provisional REA candidate must not write terminal Control Tower
        # state before its independent verifier receipt has been accepted.
        if provisional_rea:
            observation = {
                "recorded": False,
                "reason": "awaiting_independent_verification",
                "proposal_executable": False,
            }
            orchestration = {
                "phase": "STOP",
                "next_action": "REPORT_BLOCKED",
                "reason_code": "independent_verification_pending",
                "allow_continue": False,
                "repair_executed": False,
            }
            observation_error = False
        else:
            # First persist a sanitized observation, then let the single
            # orchestrator combine it with the task and Recovery AI evidence.
            try:
                from scripts.control_tower_loop_observer import record_loop_observation
                observation = record_loop_observation(
                    args.state.parent / "control-tower-observations.jsonl", result
                )
            except Exception as exc:
                # Keep the loop fail-closed; expose only bounded source locations.
                # Never persist raw exception text, locals, or full filesystem paths.
                import traceback
                frames = traceback.extract_tb(exc.__traceback__)[-5:]
                frame_summary = [
                    {
                        "file": Path(frame.filename).name[:80],
                        "line": int(frame.lineno),
                        "function": str(frame.name)[:80],
                    }
                    for frame in frames
                ]
                observation = {
                    "recorded": False,
                    "reason": "observation_" + type(exc).__name__,
                    "exception_frames": frame_summary,
                    "proposal_executable": False,
                }
                print(
                    "[CONTROL-TOWER] exception_frames="
                    + json.dumps(frame_summary, sort_keys=True),
                    flush=True,
                )
            result["control_tower"] = observation
            observation_error = not (isinstance(observation, dict) and observation.get("recorded") is True)

            try:
                from scripts.control_tower_orchestrator import coordinate_outcome
                orchestration = coordinate_outcome(result)
            except Exception:
                orchestration = {
                    "phase": "STOP",
                    "next_action": "STOP_AND_REPORT",
                    "reason_code": "orchestrator_error",
                    "allow_continue": False,
                    "repair_executed": False,
                }

        if result.get("status") == "PASS" and orchestration.get("allow_continue") is not True:
            # A claimed PASS without complete orchestration evidence is a failure.
            # Verified NO_CHANGE is a distinct terminal outcome: it must be reported
            # without being rewritten as FAIL or counted against Recovery AI.
            result["status"] = "FAIL"
            result["exit_code"] = 1
            result["failure_reason"] = "control_tower_orchestration_invalid_evidence"
            try:
                from scripts.recovery_ai_loop_adapter import record_loop_outcome
                result["recovery_ai"] = record_loop_outcome(
                    args.state.parent / "recovery-ai-state.json", result
                )
            except Exception:
                recovery_error = True
                result["recovery_ai"] = {"recorded": False, "reason": "state_persistence_failed"}
            try:
                observation = record_loop_observation(
                    args.state.parent / "control-tower-observations.jsonl", result
                )
            except Exception:
                observation = {
                    "recorded": False,
                    "reason": "observation_or_persistence_failed",
                    "proposal_executable": False,
                }
            result["control_tower"] = observation
            try:
                orchestration = coordinate_outcome(result)
            except Exception:
                orchestration = {
                    "phase": "STOP",
                    "next_action": "STOP_AND_REPORT",
                    "reason_code": "orchestrator_error",
                    "allow_continue": False,
                    "repair_executed": False,
                }

        result["control_tower"] = {**observation, "orchestration": orchestration}

        with args.results.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(result, ensure_ascii=False) + "\n")

        if observation_error:
            print(
                f"MINIMAL_LOOP:HALT task={task['id']} reason=control_tower_observation_persist_failed",
                flush=True,
            )
            return 1

        if recovery_error:
            print(
                f"MINIMAL_LOOP:HALT task={task['id']} reason=recovery_ai_state_persist_failed",
                flush=True,
            )
            return 1

        if (
            result.get("status") == "NO_CHANGE"
            and result.get("exit_code") == 0
            and orchestration.get("next_action") == "REPORT_NO_CHANGE"
            and orchestration.get("reason_code") == "verified_no_change"
        ):
            # NO_CHANGE is a verified, non-success terminal report. Exit cleanly so
            # the workflow can publish it, but never mark the task completed or
            # continue to another task in this run.
            print(
                f"MINIMAL_LOOP=NO_CHANGE task={task['id']} reason=verified_no_change",
                flush=True,
            )
            return 0

        if orchestration.get("allow_continue") is not True:
            print(
                f"MINIMAL_LOOP:HALT task={task['id']} reason={orchestration.get('reason_code', 'orchestration_blocked')}",
                flush=True,
            )
            if result.get("status") == "BLOCKED" and result.get("exit_code") in {81, 82, 83} and isinstance(result.get("gate_evidence"), dict):
                return int(result["exit_code"])
            return 1

        if result["exit_code"] != 0 or result["status"] not in {"PASS", "NO_CHANGE"}:
            print(f"MINIMAL_LOOP:HALT task={task['id']} status={result['status']}", flush=True)
            return 1

        print(f"MINIMAL_LOOP={result['status']} task={task['id']}", flush=True)
        completed.add(str(task["id"]))

    print("MINIMAL_LOOP=COMPLETE", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

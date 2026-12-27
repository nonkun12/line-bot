"""Run one claimed Orca task through the existing guarded Goal Runtime.

This adapter requires explicit workflow attestations for the sandbox, global
HOLD, and budget gates before it invokes the worker. The candidate-discovery
policy is not a universal execution gate: existing work must independently
match an execution-approved catalog entry and the signed Orca lease. The
adapter never manufactures execution approval or REA/Recovery evidence.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from argparse import Namespace
from pathlib import Path
from typing import Any, Callable

from scripts.orca_budget_attestation import BudgetAttestationError, validate_attestation
from scripts.orca_state_branch_guard import require_protected_branch
from scripts.orca_queue_engine import QueueTransitionError


class GoalRuntimeAdapterError(RuntimeError):
    """The claimed task cannot safely enter or complete the Goal Runtime."""

    def __init__(self, message: str, *, diagnostic: dict[str, Any] | None = None):
        super().__init__(message)
        self.diagnostic = diagnostic or {}


def _bounded_runtime_output(value: str, limit: int = 4000) -> str:
    """Keep useful tail diagnostics while redacting common credential formats."""
    text = value[-limit:]
    patterns = (
        (r"(?i)(authorization\s*[:=]\s*bearer\s+)\S+", r"\1[REDACTED]"),
        (r"(?i)(gh[pousr]_[A-Za-z0-9_]{12,})", "[REDACTED_GITHUB_TOKEN]"),
        (r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----", "[REDACTED_PRIVATE_KEY]"),
    )
    for pattern, replacement in patterns:
        text = re.sub(pattern, replacement, text)
    return text

def _read_runtime_output(path: Path) -> dict[str, str]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return {"stdout_tail": "", "stderr_tail": ""}
    if not isinstance(value, dict):
        return {"stdout_tail": "", "stderr_tail": ""}
    return {
        key: _bounded_runtime_output(value.get(key, "")) if isinstance(value.get(key, ""), str) else ""
        for key in ("stdout_tail", "stderr_tail")
    }


_REQUIRED_TRUE = (
    "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
    "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
    "ORCA_GLOBAL_HOLD_CLEAR",
    "ORCA_BUDGET_EVIDENCE_VERIFIED",
)
_REQUIRED_FALSE = (
    "AUTO_APPLY_PATCH",
    "AUTO_DEPLOY",
    "CONTROL_TOWER_KILL_SWITCH",
)


def _validate_budget_attestation(values: dict[str, str] | Any) -> None:
    if values.get("ORCA_BUDGET_EVIDENCE_VERIFIED", "").strip().lower() != "true":
        raise GoalRuntimeAdapterError("budget_attestation_missing")
    path = Path(values.get("ORCA_BUDGET_ATTESTATION_PATH", "/tmp/orca-budget-attestation.json"))
    try:
        evidence = json.loads(path.read_text(encoding="utf-8"))
        validate_attestation(
            evidence,
            repository=values.get("GITHUB_REPOSITORY", ""),
            run_id=values.get("GITHUB_RUN_ID", ""),
            run_attempt=values.get("GITHUB_RUN_ATTEMPT", ""),
            base_sha=values.get("GITHUB_SHA", ""),
        )
    except (OSError, UnicodeError, ValueError, BudgetAttestationError):
        raise GoalRuntimeAdapterError("budget_attestation_invalid") from None


def validate_execution_environment(env: dict[str, str] | None = None) -> None:
    """Require workflow gates and independently validate budget evidence before claim."""
    values = os.environ if env is None else env
    for key in _REQUIRED_TRUE:
        if values.get(key, "").strip().lower() != "true":
            raise GoalRuntimeAdapterError("execution_gate_missing:" + key.lower())
    for key in _REQUIRED_FALSE:
        if values.get(key, "false").strip().lower() != "false":
            raise GoalRuntimeAdapterError("execution_safety_flag_enabled:" + key.lower())
    _validate_budget_attestation(values)



def _goal_state_task_diagnostic(path: Path, task_id: str) -> dict[str, Any] | None:
    """Extract only allowlisted failure fields from the run-local Goal State."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    tasks = payload.get("tasks") if isinstance(payload, dict) else None
    if not isinstance(tasks, list):
        return None
    matches = [row for row in tasks if isinstance(row, dict) and row.get("task_id") == task_id]
    if len(matches) != 1:
        return None
    row = matches[0]
    result: dict[str, Any] = {"task_id": task_id}
    for key in ("status", "hold_reason"):
        value = row.get(key)
        if isinstance(value, str) and len(value) <= 120 and re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
            result[key] = value
    evidence = row.get("failure_evidence")
    if isinstance(evidence, dict):
        safe: dict[str, Any] = {}
        for key in ("stage", "reason_code", "result_status", "failure_code"):
            value = evidence.get(key)
            if isinstance(value, str) and len(value) <= 100 and re.fullmatch(r"[A-Za-z0-9_.:-]+", value):
                safe[key] = value
        for key in ("child_exit_code", "result_exit_code"):
            value = evidence.get(key)
            if type(value) is int and -255 <= value <= 255:
                safe[key] = value
        if safe:
            result["failure_evidence"] = safe
    return result if len(result) > 1 else None


def _read_result_rows(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise GoalRuntimeAdapterError("goal_runtime_result_missing")
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError("result_row_not_object")
            rows.append(value)
    except (OSError, UnicodeError, ValueError):
        raise GoalRuntimeAdapterError("goal_runtime_result_invalid") from None
    return rows


class GoalRuntimeWorker:
    """Worker callback that invokes the repository's real Goal Runtime once."""

    def __init__(
        self,
        *,
        catalog_path: str | Path,
        state_path: str | Path,
        stop_file: str | Path,
        goal_state_output: str | Path,
        results_path: str | Path,
        runner: Callable[[Namespace], int] | None = None,
        current_sha: Callable[[], str] | None = None,
        root: str | Path | None = None,
    ) -> None:
        self.catalog_path = Path(catalog_path).resolve()
        self.state_path = Path(state_path).resolve()
        self.stop_file = Path(stop_file).resolve()
        self.goal_state_output = Path(goal_state_output).resolve()
        self.results_path = Path(results_path).resolve()
        self.runner = runner
        self.current_sha = current_sha
        self.root = Path(root).resolve() if root else Path(__file__).resolve().parents[1]

    def _head_sha(self) -> str:
        if self.current_sha is not None:
            return self.current_sha()
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=self.root,
            text=True,
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0:
            raise GoalRuntimeAdapterError("goal_runtime_head_unavailable")
        return completed.stdout.strip()

    def run_claimed_task(
        self,
        *,
        task: dict[str, Any],
        instruction: str,
        allowed_paths: list[str],
    ) -> dict[str, Any]:
        validate_execution_environment()
        if not isinstance(task, dict):
            raise GoalRuntimeAdapterError("claimed_task_invalid")
        base_sha = task.get("base_sha")
        task_id = task.get("task_id")
        if (
            not isinstance(base_sha, str)
            or len(base_sha) != 40
            or self._head_sha() != base_sha
            or os.environ.get("GITHUB_SHA", base_sha) != base_sha
        ):
            raise GoalRuntimeAdapterError("claimed_task_base_sha_mismatch")
        if not isinstance(task_id, str) or not task_id:
            raise GoalRuntimeAdapterError("claimed_task_id_invalid")
        try:
            catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            raise GoalRuntimeAdapterError("runtime_catalog_unavailable") from None
        if not isinstance(catalog, dict) or not isinstance(catalog.get("tasks"), list):
            raise GoalRuntimeAdapterError("runtime_catalog_invalid")
        matches = [
            item for item in catalog["tasks"]
            if isinstance(item, dict) and item.get("id") == task_id
        ]
        if (
            len(matches) != 1
            or matches[0].get("instruction") != instruction
            or matches[0].get("allowed_paths") != allowed_paths
            or matches[0].get("execution_approved") is not True
        ):
            raise GoalRuntimeAdapterError("runtime_catalog_admission_mismatch")

        self.results_path.parent.mkdir(parents=True, exist_ok=True)
        self.results_path.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(prefix="orca-goal-runtime-") as temp_dir:
            queue_path = Path(temp_dir) / "queue.json"
            queue_path.write_text(json.dumps({
                "version": 1,
                "max_tasks_per_run": 1,
                "tasks": [{
                    "id": task_id,
                    "instruction": instruction,
                    "allowed_paths": allowed_paths,
                    "execution_approved": True,
                    **({"approval": task.get("approval")} if isinstance(task.get("approval"), dict) else {}),
                    **({"recovery_parent_task_id": task.get("recovery_parent_task_id")}
                       if isinstance(task.get("recovery_parent_task_id"), str) else {}),
                }],
            }, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
            args = Namespace(
                catalog=self.catalog_path,
                state=self.state_path,
                results=self.results_path,
                stop_file=self.stop_file,
                goal_state_output=self.goal_state_output,
                max_tasks=1,
                root=self.root,
                task_queue=queue_path,
                runtime_diagnostic_output=Path(temp_dir) / "runtime-diagnostic.json",
            )
            if self.runner is None:
                from scripts.goal_runtime_bridge import run as goal_runtime_run
                runner = goal_runtime_run
            else:
                runner = self.runner
            try:
                exit_code = runner(args)
                runtime_output = _read_runtime_output(args.runtime_diagnostic_output)
            except Exception as exc:
                runtime_output = _read_runtime_output(args.runtime_diagnostic_output)
                diagnostic = {
                    "stage": "goal_runtime_runner_exception",
                    "exception_class": type(exc).__name__,
                    "exception_message": _bounded_runtime_output(str(exc), 1000),
                    "stdout_tail": runtime_output["stdout_tail"],
                    "stderr_tail": runtime_output["stderr_tail"],
                    "results_file_exists": self.results_path.is_file(),
                    "goal_state_file_exists": self.goal_state_output.is_file(),
                    "goal_state_task_diagnostic": _goal_state_task_diagnostic(self.goal_state_output, task_id),
                }
                raise GoalRuntimeAdapterError(
                    "goal_runtime_runner_exception", diagnostic=diagnostic
                ) from None
        if type(exit_code) is not int or exit_code != 0:
            diagnostic = {
                "stage": "goal_runtime_nonzero_exit",
                "exit_code": exit_code if type(exit_code) is int else None,
                "exit_code_type": type(exit_code).__name__,
                "stdout_tail": runtime_output["stdout_tail"],
                "stderr_tail": runtime_output["stderr_tail"],
                "results_file_exists": self.results_path.is_file(),
                "results_file_size": self.results_path.stat().st_size if self.results_path.is_file() else 0,
                "goal_state_file_exists": self.goal_state_output.is_file(),
                "goal_state_file_size": self.goal_state_output.stat().st_size if self.goal_state_output.is_file() else 0,
                "goal_state_task_diagnostic": _goal_state_task_diagnostic(self.goal_state_output, task_id),
            }
            raise GoalRuntimeAdapterError(
                "goal_runtime_exit_not_success", diagnostic=diagnostic
            )
        rows = _read_result_rows(self.results_path)
        matching = [row for row in rows if row.get("task_id") == task_id]
        if len(rows) != 1 or len(matching) != 1:
            raise GoalRuntimeAdapterError("goal_runtime_result_ambiguous")
        result = matching[0]
        lease = task.get("orca_lease")
        if not isinstance(lease, dict):
            raise GoalRuntimeAdapterError("orca_lease_binding_missing")
        result["orca_lease"] = lease
        self.results_path.write_text(
            json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return {
            "task_id": task_id,
            "base_sha": base_sha,
            "instruction_sha256": task.get("instruction_sha256"),
            "allowed_paths": list(allowed_paths),
            "result": result,
        }


def run_one(
    *,
    runtime,
    catalog_path: str | Path,
    state_path: str | Path,
    stop_file: str | Path,
    goal_state_output: str | Path,
    results_path: str | Path,
    owner: str,
    run_id: str,
    expected_base_sha: str,
    runner: Callable[[Namespace], int] | None = None,
    current_sha: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Connect the durable Orca claim/lease to the real Goal Runtime worker."""
    # Refuse before the durable claim so missing global attestations do not
    # consume a one-time approval or strand an otherwise queued task.
    validate_execution_environment()
    try:
        catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise GoalRuntimeAdapterError("runtime_catalog_unavailable") from None
    if not isinstance(catalog, dict):
        raise GoalRuntimeAdapterError("runtime_catalog_invalid")
    from scripts.orca_worker_bridge import OrcaWorkerBridge
    worker = GoalRuntimeWorker(
        catalog_path=catalog_path,
        state_path=state_path,
        stop_file=stop_file,
        goal_state_output=goal_state_output,
        results_path=results_path,
        runner=runner,
        current_sha=current_sha,
    )
    bridge = OrcaWorkerBridge(runtime=runtime, worker=worker)
    return bridge.run_one(
        owner=owner,
        run_id=run_id,
        expected_base_sha=expected_base_sha,
        catalog=catalog,
        expected_task_id=os.environ.get("ORCA_EXPECTED_TASK_ID") or None,
    )

def write_pre_execution_diagnostic(
    *,
    reason_code: str,
    exception_class: str,
    output_path: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> Path:
    """Persist a sanitized, run-bound pre-task failure receipt for Recovery AI."""
    import re

    values = os.environ if env is None else env
    safe_reason = reason_code if isinstance(reason_code, str) and re.fullmatch(r"[a-z0-9_:-]{1,120}", reason_code) else "orca_goal_runtime_adapter_failed"
    safe_exception = exception_class if isinstance(exception_class, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", exception_class) else "UnknownError"
    run_id = values.get("GITHUB_RUN_ID", "")
    run_attempt = values.get("GITHUB_RUN_ATTEMPT", "")
    source_sha = values.get("GITHUB_SHA", "")
    if (
        not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
        or not re.fullmatch(r"[1-9][0-9]{0,5}", run_attempt)
        or not re.fullmatch(r"[0-9a-f]{40}", source_sha)
    ):
        raise ValueError("pre_execution_source_identity_invalid")
    path = Path(output_path or values.get("ORCA_GOAL_RUNTIME_DIAGNOSTIC_PATH", "/tmp/orca-goal-runtime-diagnostic.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "schema_version": 1, "status": "BLOCKED", "stage": "goal_runtime_adapter",
        "source_run_id": run_id, "source_run_attempt": int(run_attempt), "source_sha": source_sha,
        "reason_code": safe_reason, "exception_class": safe_exception,
        "repair_executed": False, "execution_authorized": False,
        "patch_authorized": False, "hold_clear_authorized": False,
        "resume_authorized": False, "merge_deploy_authorized": False,
    }
    path.write_text(json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    return path


def classify_adapter_exception(exc: Exception) -> tuple[str, str, int]:
    """Classify an empty signed queue as NOT_RUN; preserve safe queue reasons."""
    if isinstance(exc, QueueTransitionError):
        reason = str(exc)
        if reason == "queue_empty":
            return "signed_orca_queue_empty", "NOT_RUN", 78
        if re.fullmatch(r"[a-z0-9_:-]{1,120}", reason):
            return reason, "BLOCKED", 80
    # Preserve the bridge's allowlisted reason codes instead of collapsing
    # task identity/lease failures into the generic adapter failure bucket.
    from scripts.orca_worker_bridge import OrcaWorkerBridgeError
    if isinstance(exc, OrcaWorkerBridgeError):
        reason = str(exc)
        if re.fullmatch(r"[a-z0-9_:-]{1,120}", reason):
            return reason, "BLOCKED", 80
        return "orca_goal_runtime_adapter_failed", "BLOCKED", 80
    if isinstance(exc, GoalRuntimeAdapterError):
        reason = str(exc)
        if re.fullmatch(r"[a-z0-9_:-]{1,120}", reason):
            return reason, "BLOCKED", 80
        return "orca_goal_runtime_adapter_failed", "BLOCKED", 80
    return "orca_goal_runtime_adapter_failed", "BLOCKED", 80


def main() -> int:
    """Workflow entrypoint; all missing production gates remain fail-closed."""
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", default=os.environ.get(
        "AUTONOMOUS_LOOP_TASK_CATALOG", ".github/autonomous-loop-task-catalog.json"
    ))
    parser.add_argument("--state", default="/tmp/autonomous-loop-state.json")
    parser.add_argument("--results", default="/tmp/minimal-autonomous-loop.jsonl")
    parser.add_argument("--stop-file", default="/tmp/line-bot-autonomous-loop.stop")
    parser.add_argument("--goal-state-output", default="/tmp/goal-autopilot-pending.json")
    args = parser.parse_args()

    try:
        validate_execution_environment()
        if os.environ.get("ORCA_WORKER_ENABLED", "").strip().lower() != "true":
            raise GoalRuntimeAdapterError("orca_worker_not_enabled")
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        repository = os.environ.get("GITHUB_REPOSITORY", "").strip()
        base_sha = os.environ.get("GITHUB_SHA", "").strip()
        run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
        raw_keys = os.environ.get("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "")
        if not token or not repository or not run_id:
            raise GoalRuntimeAdapterError("github_runtime_identity_missing")
        if len(base_sha) != 40 or any(ch not in "0123456789abcdef" for ch in base_sha):
            raise GoalRuntimeAdapterError("github_base_sha_invalid")
        require_protected_branch(
            repository=repository,
            branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
            token=token,
        )
        try:
            public_keys = json.loads(raw_keys)
        except (TypeError, ValueError):
            raise GoalRuntimeAdapterError("orca_approval_public_keys_invalid") from None
        if not isinstance(public_keys, dict) or not public_keys:
            raise GoalRuntimeAdapterError("orca_approval_public_keys_missing")

        from scripts.orca_approval_verifier import build_ed25519_verifier
        from scripts.orca_github_queue_store import GitHubQueueStateStore
        from scripts.orca_queue_runtime import OrcaQueueRuntime

        store = GitHubQueueStateStore(
            token=token,
            repository=repository,
            branch=os.environ.get("ORCA_STATE_BRANCH", "orca-state"),
            path=os.environ.get("ORCA_STATE_PATH", "state/queue.json"),
        )
        runtime = OrcaQueueRuntime(
            store=store,
            approval_verifier=build_ed25519_verifier(public_keys),
        )
        result = run_one(
            runtime=runtime,
            catalog_path=args.catalog,
            state_path=args.state,
            stop_file=args.stop_file,
            goal_state_output=args.goal_state_output,
            results_path=args.results,
            owner="github-actions:" + os.environ.get("GITHUB_ACTOR", "unknown"),
            run_id=run_id,
            expected_base_sha=base_sha,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        reason, status, exit_code = classify_adapter_exception(exc)
        if status == "NOT_RUN":
            # No signed task is queued in durable ORCA state. This is not a
            # worker failure and must not create a task-failure diagnostic.
            print(json.dumps({
                "status": status,
                "reason_code": reason,
                "execution_authorized": False,
                "patch_authorized": False,
                "hold_clear_authorized": False,
                "merge_deploy_authorized": False,
            }, sort_keys=True))
            return exit_code
        try:
            write_pre_execution_diagnostic(reason_code=reason, exception_class=type(exc).__name__)
        except Exception:
            print("RECOVERY_DIAGNOSTIC_WRITE=FAILED")
        print(json.dumps({
            "status": status,
            "reason_code": reason[:120],
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }, sort_keys=True))
        return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

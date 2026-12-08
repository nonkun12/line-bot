"""Run one claimed Orca task through the existing guarded Goal Runtime.

This adapter deliberately requires explicit workflow attestations for the
sandbox, policy admission, global HOLD, and budget gates before it invokes the
worker. It never manufactures execution approval or REA/Recovery evidence.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from argparse import Namespace
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch


class GoalRuntimeAdapterError(RuntimeError):
    """The claimed task cannot safely enter or complete the Goal Runtime."""


_REQUIRED_TRUE = (
    "AUTONOMOUS_LOOP_EXECUTION_ENABLED",
    "AUTONOMOUS_TEST_ADMISSION_SANDBOX_READY",
    "AUTONOMOUS_TEST_ADMISSION_POLICY",
    "ORCA_GLOBAL_HOLD_CLEAR",
    "ORCA_BUDGET_EVIDENCE_VERIFIED",
)
_REQUIRED_FALSE = (
    "AUTO_APPLY_PATCH",
    "AUTO_DEPLOY",
    "CONTROL_TOWER_KILL_SWITCH",
)


def validate_execution_environment(env: dict[str, str] | None = None) -> None:
    """Require workflow-attested gates before claiming work reaches the worker."""
    values = os.environ if env is None else env
    for key in _REQUIRED_TRUE:
        if values.get(key, "").strip().lower() != "true":
            raise GoalRuntimeAdapterError("execution_gate_missing:" + key.lower())
    for key in _REQUIRED_FALSE:
        if values.get(key, "false").strip().lower() != "false":
            raise GoalRuntimeAdapterError("execution_safety_flag_enabled:" + key.lower())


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
                }],
            }, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
            args = Namespace(
                catalog=self.catalog_path,
                state=self.state_path,
                results=self.results_path,
                stop_file=self.stop_file,
                goal_state_output=self.goal_state_output,
                max_tasks=1,
            )
            if self.runner is None:
                from scripts.goal_runtime_bridge import run as goal_runtime_run
                runner = goal_runtime_run
            else:
                runner = self.runner
            with patch.dict(os.environ, {
                "AUTONOMOUS_LOOP_TASK_QUEUE": str(queue_path),
                "GITHUB_SHA": base_sha,
            }):
                exit_code = runner(args)
        if type(exit_code) is not int or exit_code != 0:
            raise GoalRuntimeAdapterError("goal_runtime_exit_not_success")
        rows = _read_result_rows(self.results_path)
        matching = [row for row in rows if row.get("task_id") == task_id]
        if len(rows) != 1 or len(matching) != 1:
            raise GoalRuntimeAdapterError("goal_runtime_result_ambiguous")
        result = matching[0]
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
    )

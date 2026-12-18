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

from scripts.orca_worker_admission import create_worker_proof
from argparse import Namespace
from pathlib import Path
from typing import Any, Callable

from scripts.orca_budget_attestation import BudgetAttestationError, validate_attestation
from scripts.orca_state_branch_guard import require_protected_branch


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


def _workflow_worker_owner(env: dict[str, str] | Any = os.environ) -> str:
    """Build a lease owner in the authenticated workflow actor namespace."""
    actor = env.get("GITHUB_ACTOR", "").strip()
    worker_id = env.get("ORCA_WORKER_ID", "worker-1").strip()
    if (
        not actor
        or not worker_id
        or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for ch in worker_id)
    ):
        raise GoalRuntimeAdapterError("github_worker_identity_invalid")
    return f"github-actions:{actor}:{worker_id}"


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
            temp_root = Path(temp_dir)
            lease = task.get("orca_lease")
            if not isinstance(lease, dict) or not all(
                isinstance(lease.get(key), str) and lease[key].strip()
                for key in ("lease_id", "owner", "run_id")
            ):
                raise GoalRuntimeAdapterError("orca_lease_binding_missing")
            workflow_actor = os.environ.get("GITHUB_ACTOR", "").strip()
            expected_owner_prefix = "github-actions:" + workflow_actor + ":"
            expected_run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
            # Each worker needs a distinct owner suffix within the same workflow run.
            # The durable lease binds the complete owner string; this boundary binds
            # its namespace to the authenticated GitHub Actions actor.
            if (
                not workflow_actor
                or not lease["owner"].startswith(expected_owner_prefix)
                or not lease["owner"][len(expected_owner_prefix):].strip()
                or not expected_run_id
                or lease["run_id"] != expected_run_id
            ):
                raise GoalRuntimeAdapterError("orca_lease_workflow_identity_mismatch")
            proof_key, proof = create_worker_proof(task=task, instruction=instruction, allowed_paths=allowed_paths, catalog_bytes=self.catalog_path.read_bytes(), base_sha=base_sha)
            proof_path = temp_root / "worker-admission-proof.json"
            proof_path.write_text(json.dumps(proof, sort_keys=True) + chr(10), encoding="utf-8")
            proof_path.chmod(0o600)
            queue_path = temp_root / "queue.json"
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
                root=self.root,
                task_queue=queue_path,
                orca_admission_proof_path=proof_path,
                orca_admission_proof_key=proof_key,
                orca_expected_lease_id=lease["lease_id"],
                orca_expected_lease_owner=lease["owner"],
                orca_expected_lease_run_id=lease["run_id"],
            )
            if self.runner is None:
                from scripts.goal_runtime_bridge import run as goal_runtime_run
                runner = goal_runtime_run
            else:
                runner = self.runner
            exit_code = runner(args)
        if type(exit_code) is not int or exit_code != 0:
            raise GoalRuntimeAdapterError("goal_runtime_exit_not_success")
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
    )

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
            owner=_workflow_worker_owner(),
            run_id=run_id,
            expected_base_sha=base_sha,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, GoalRuntimeAdapterError) else "orca_goal_runtime_adapter_failed"
        print(json.dumps({
            "status": "BLOCKED",
            "reason_code": reason[:120],
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "merge_deploy_authorized": False,
        }, sort_keys=True))
        return 80


if __name__ == "__main__":
    raise SystemExit(main())

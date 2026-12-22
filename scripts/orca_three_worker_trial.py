"""Single fail-closed orchestration entrypoint for the three-worker result pipeline.

This consolidates the existing plan -> candidate publication -> REA/Recovery AI
steps without changing their validation rules or granting execution authority.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from scripts.orca_three_worker_candidate_pipeline import build_candidate_plan_from_runtime
from scripts.orca_three_worker_candidate_publisher import publish_candidate_commits
from scripts.orca_three_worker_rea_finalizer import finalize_three_worker_candidates


def run_post_execution_pipeline(
    *,
    runtime_path: str = "/tmp/orca-multi-lease-results.json",
    plan_path: str = "/tmp/orca-three-worker-candidate-plan.json",
    published_path: str = "/tmp/orca-three-worker-published-candidates.json",
    recovery_state_path: str = "/tmp/orca-three-worker-recovery-ai.json",
    final_path: str = "/tmp/orca-three-worker-rea-recovery.json",
    repo_root: str = ".",
    run_id: str,
    base_sha: str,
    token: str,
) -> dict:
    runtime = json.loads(Path(runtime_path).read_text(encoding="utf-8"))
    catalog = json.loads(
        Path(repo_root, ".github/autonomous-loop-task-catalog.json").read_text(encoding="utf-8")
    )
    plan = build_candidate_plan_from_runtime(
        runtime_result=runtime,
        catalog=catalog,
        source_run_id=int(run_id),
        base_sha=base_sha,
    )
    Path(plan_path).write_text(
        json.dumps(plan, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    published = publish_candidate_commits(plan, repo_root=repo_root)
    Path(published_path).write_text(
        json.dumps(published, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    return finalize_three_worker_candidates(
        candidates_path=published_path,
        recovery_state_path=recovery_state_path,
        output_path=final_path,
        repo_root=repo_root,
        token=token,
        run_id=run_id,
    )


def main() -> int:
    try:
        result = run_post_execution_pipeline(
            run_id=os.environ["GITHUB_RUN_ID"],
            base_sha=os.environ["GITHUB_SHA"],
            token=os.environ.get("GITHUB_TOKEN", ""),
        )
        print("THREE_WORKER_LOOP=" + result["status"])
        print(json.dumps({
            "task_count": len(result.get("results", [])),
            "execution_authorized": result.get("execution_authorized"),
            "patch_authorized": result.get("patch_authorized"),
            "hold_clear_authorized": result.get("hold_clear_authorized"),
            "recovery_ai_resume_authorized": result.get("recovery_ai_resume_authorized"),
            "merge_deploy_authorized": result.get("merge_deploy_authorized"),
        }, sort_keys=True))
        return 0
    except Exception as exc:
        reason = str(exc) if isinstance(exc, (ValueError, RuntimeError, KeyError, OSError)) else "three_worker_pipeline_failed"
        print(json.dumps({
            "status": "BLOCKED",
            "reason_code": reason[:120],
            "execution_authorized": False,
            "patch_authorized": False,
            "hold_clear_authorized": False,
            "recovery_ai_resume_authorized": False,
            "merge_deploy_authorized": False,
        }, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Independent, evidence-driven decision agent for bounded distributed-job chains.

Chain Job AI authorizes only one next bounded task after exact runtime, REA,
Control Tower, and durable completion evidence agree. It cannot clear holds,
approve merges, or deploy.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

_DEPTH = re.compile(r"continuation_depth=(\d+)")
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_HASH = re.compile(r"^[0-9a-f]{64}$")
_MAX_RESULTS = 1
MAX_CHAIN_CYCLES = 3


def _stop(reason: str, depth: int | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "agent": "ChainJobAI",
        "schema_version": 1,
        "decision": "STOP",
        "continue": False,
        "reason": reason,
    }
    if depth is not None:
        result["depth"] = depth
    return result


def _one_file(root: Path, name: str) -> Path | None:
    matches = sorted(path for path in root.rglob(name) if path.is_file())
    return matches[0] if len(matches) == 1 else None


def decide(
    artifact_dir: Path,
    run_name: str,
    conclusion: str,
    *,
    evidence_download_outcome: str = "success",
    kill_switch: str | bool = False,
    max_cycles: int = MAX_CHAIN_CYCLES,
) -> dict[str, Any]:
    """Return a fail-closed continuation decision from immutable run evidence."""
    if type(max_cycles) is not int or not 1 <= max_cycles <= MAX_CHAIN_CYCLES:
        return _stop("invalid_depth_limit")
    if kill_switch is True or (
        isinstance(kill_switch, str) and kill_switch.strip().lower() == "true"
    ):
        return _stop("kill_switch_enabled")
    if conclusion != "success":
        return _stop("source_run_not_success")
    match = _DEPTH.search(run_name if isinstance(run_name, str) else "")
    if match is None:
        return _stop("continuation_depth_missing")
    depth = int(match.group(1))
    if depth >= max_cycles - 1:
        return _stop("bounded_depth_limit", depth)
    if evidence_download_outcome != "success":
        return _stop("missing_or_unreadable_artifact", depth)

    result_path = _one_file(artifact_dir, "minimal-autonomous-loop.jsonl")
    state_path = _one_file(artifact_dir, "autonomous-loop-state.json")
    if result_path is None or state_path is None:
        return _stop("missing_or_ambiguous_evidence", depth)
    try:
        rows = []
        for line in result_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                return _stop("invalid_task_result_row", depth)
            rows.append(row)
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return _stop("invalid_evidence", depth)

    # A chain hop is exactly one task. Never chain a batch whose per-task
    # boundaries or approvals could be obscured by aggregate workflow success.
    if len(rows) != _MAX_RESULTS:
        return _stop("exactly_one_task_required", depth)

    task_ids: list[str] = []
    for row in rows:
        task_id = row.get("task_id")
        if row.get("status") != "PASS":
            return _stop("task_status_not_verified_pass", depth)
        if type(row.get("exit_code")) is not int or row["exit_code"] != 0:
            return _stop("task_exit_code_not_zero", depth)
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            return _stop("missing_or_invalid_task_id", depth)

        rea = row.get("rea_artifact")
        if not isinstance(rea, dict) or rea.get("status") != "PASS":
            return _stop("rea_artifact_not_verified_pass", depth)
        base_sha = row.get("base_sha")
        produced_sha = row.get("produced_sha")
        if (
            rea.get("task_id") != task_id
            or not isinstance(base_sha, str) or not _SHA.fullmatch(base_sha)
            or not isinstance(produced_sha, str) or not _SHA.fullmatch(produced_sha)
            or rea.get("base_sha") != base_sha
            or rea.get("head_sha") != produced_sha
            or not isinstance(rea.get("evidence_sha256"), str)
            or not _HASH.fullmatch(rea["evidence_sha256"])
        ):
            return _stop("rea_artifact_identity_mismatch", depth)
        independent = rea.get("independent_verification")
        if (
            rea.get("tests") != "PASS" or rea.get("diff_scan") != "PASS"
            or not isinstance(independent, dict)
            or independent.get("reason_code") != "independent_pytest_passed"
            or independent.get("verified_sha") != produced_sha
            or type(independent.get("verification_run_id")) is not int
            or independent["verification_run_id"] <= 0
        ):
            return _stop("rea_independent_tests_or_diff_not_pass", depth)
        if rea.get("stop_state") != "INACTIVE" or rea.get("hold_state") != "CLEAR":
            return _stop("rea_stop_or_hold_not_clear", depth)
        if any(rea.get(key) is not False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized",
            "merge_deploy_authorized",
        )):
            return _stop("rea_authority_violation", depth)

        tower = row.get("control_tower")
        orchestration = tower.get("orchestration") if isinstance(tower, dict) else None
        if not isinstance(tower, dict) or tower.get("recorded") is not True:
            return _stop("control_tower_evidence_missing", depth)
        if not isinstance(orchestration, dict) or orchestration.get("allow_continue") is not True:
            return _stop("control_tower_denied_continue", depth)
        if row.get("failure_reason"):
            return _stop("failure_reason_present", depth)
        task_ids.append(task_id)

    completed = state.get("completed") if isinstance(state, dict) else None
    if not isinstance(completed, list) or not all(isinstance(item, str) for item in completed):
        return _stop("durable_completion_state_invalid", depth)
    if any(task_id not in completed for task_id in task_ids):
        return _stop("durable_completion_not_confirmed", depth)

    return {
        "agent": "ChainJobAI",
        "schema_version": 1,
        "decision": "CONTINUE",
        "continue": True,
        "reason": "verified_pass_rea_and_durable_completion",
        "depth": depth,
        "next_depth": depth + 1,
        "verified_task_ids": task_ids,
        "verified_task_count": len(task_ids),
        "permissions": {
            "execute_task": False,
            "create_task": False,
            "clear_hold": False,
            "modify_source": False,
            "merge": False,
            "deploy": False,
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-dir", type=Path, required=True)
    parser.add_argument("--run-name", required=True)
    parser.add_argument("--conclusion", required=True)
    parser.add_argument("--evidence-download-outcome", default="success")
    parser.add_argument("--kill-switch", default="false")
    parser.add_argument("--max-cycles", type=int, default=MAX_CHAIN_CYCLES)
    parser.add_argument("--github-output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = decide(
        args.artifact_dir,
        args.run_name,
        args.conclusion,
        evidence_download_outcome=args.evidence_download_outcome,
        kill_switch=args.kill_switch,
        max_cycles=args.max_cycles,
    )
    with args.github_output.open("a", encoding="utf-8") as output:
        output.write(f"continue={'true' if report['continue'] else 'false'}\n")
        if "depth" in report:
            output.write(f"depth={report['depth']}\n")
        if report["continue"]:
            output.write(f"task_id={report['verified_task_ids'][-1]}\n")
            output.write(f"next_depth={report['next_depth']}\n")
    print("CHAIN_JOB_AI_DECISION=" + json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

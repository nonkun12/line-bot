"""Optional zero-cost local pre-gate; its receipt never authorizes a merge."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from check_test_tampering import CHECKER_VERSION, inspect_diff

RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
HEX40 = re.compile(r"[0-9a-f]{40}")


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], check=check, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True,
                        help="Exact commit/tag/ref before the change; never use an implicit moving base.")
    parser.add_argument("--head-ref", default="HEAD")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--stability-check", action="store_true", help="Run deterministic shuffled/repeated pytest passes before promotion.")
    parser.add_argument("--stability-seeds", default="101,202,303")
    parser.add_argument("--stability-repeat-count", type=int, default=2)
    parser.add_argument("--state-file", type=Path, default=Path(".loop_state/l1_state.json"))
    parser.add_argument("--attestation-file", type=Path, default=Path(".loop_state/l1_attestation.json"))
    args = parser.parse_args()

    state: dict[str, Any] = {
        "schema_version": 1, "run_id": args.run_id, "decision": "HALT",
        "reason": "pre_gate_not_completed", "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        if not RUN_ID.fullmatch(args.run_id):
            raise ValueError("invalid_run_id")
        base_sha = git("rev-parse", "--verify", f"{args.base_ref}^{{commit}}").stdout.strip()
        head_sha = git("rev-parse", "--verify", f"{args.head_ref}^{{commit}}").stdout.strip()
        if not HEX40.fullmatch(base_sha) or not HEX40.fullmatch(head_sha):
            raise ValueError("invalid_commit_identity")
        untracked = git("ls-files", "--others", "--exclude-standard").stdout.splitlines()
        if untracked:
            raise ValueError("untracked_files_present_commit_or_remove_them_before_l1")
        diff = git("diff", "--no-ext-diff", "--no-renames", base_sha).stdout
        touched = sorted(filter(None, git("diff", "--name-only", base_sha).stdout.splitlines()))
        tamper = inspect_diff(base_sha, head_sha)
        # L1 attests only a clean, committed snapshot. This makes the exact
        # base..head patch reproducible by the independent L2 runner.
        if git("status", "--porcelain").stdout.strip():
            raise ValueError("working_tree_not_clean_commit_changes_before_l1")
        merge_base = git("merge-base", base_sha, head_sha).stdout.strip()
        if merge_base != base_sha:
            raise ValueError("base_ref_must_be_ancestor_of_head_ref")
        deterministic_env = os.environ.copy()
        deterministic_env.update({
            "TZ": "UTC", "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8",
            "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1",
        })
        drift = subprocess.run(
            [sys.executable, "scripts/check_l1_drift.py"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=deterministic_env,
        )
        if drift.returncode != 0:
            raise ValueError("l1_environment_drift_check_failed")
        drift_text = (drift.stdout or "") + "\n" + (drift.stderr or "")
        drift_sha = hashlib.sha256(drift_text.encode("utf-8")).hexdigest()
        pytest = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-m", "not quarantine", "-o", "cache_dir=/tmp/pytest_l1_cache"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=deterministic_env,
        )
        test_log = (pytest.stdout or "") + "\n" + (pytest.stderr or "")
        quarantine = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-m", "quarantine", "--junitxml=/tmp/pytest_l1_quarantine.xml"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env=deterministic_env,
        )
        quarantine_log = (quarantine.stdout or "") + "\n" + (quarantine.stderr or "")
        quarantine_status = ("NO_TESTS" if quarantine.returncode == 5 and "no tests ran" in quarantine_log.lower()
                             else ("PASS" if quarantine.returncode == 0 else "OBSERVATION_FAILED"))
        stability_runs: list[dict[str, Any]] = []
        if args.stability_check and pytest.returncode == 0:
            seeds = [int(value.strip()) for value in args.stability_seeds.split(",") if value.strip()]
            if not seeds or len(set(seeds)) != len(seeds) or any(seed < 0 for seed in seeds):
                raise ValueError("invalid_stability_seeds")
            if type(args.stability_repeat_count) is not int or not 2 <= args.stability_repeat_count <= 5:
                raise ValueError("stability_repeat_count_must_be_2_to_5")
            for seed in seeds:
                stability_env = deterministic_env.copy()
                stability_env["L1_RANDOM_SEED"] = str(seed)
                stability_env["L1_REPEAT_COUNT"] = str(args.stability_repeat_count)
                run = subprocess.run(
                    [sys.executable, "-m", "pytest", "-q", "-m", "not quarantine", "-p", "scripts.l1_pytest_stability",
                     "-o", "cache_dir=/tmp/pytest_l1_stability_cache"],
                    capture_output=True, text=True, encoding="utf-8", errors="replace",
                    env=stability_env,
                )
                log = (run.stdout or "") + "\n" + (run.stderr or "")
                test_log += f"\n[L1_STABILITY seed={seed}]\n" + log
                stability_runs.append({
                    "seed": seed, "repeat_count": args.stability_repeat_count,
                    "exit_code": run.returncode,
                    "log_sha256": hashlib.sha256(log.encode("utf-8")).hexdigest(),
                    "decision": "PASS" if run.returncode == 0 else "HALT",
                })
                if run.returncode != 0:
                    break
        elif args.stability_check:
            stability_runs.append({"decision": "NOT_RUN", "reason": "baseline_pytest_failed"})
        test_log_sha = hashlib.sha256(test_log.encode("utf-8")).hexdigest()
        stability_passed = not args.stability_check or (
            len(stability_runs) == len([v for v in args.stability_seeds.split(",") if v.strip()])
            and all(item["decision"] == "PASS" for item in stability_runs)
        )
        passed = pytest.returncode == 0 and stability_passed and tamper["status"] == "CLEAR"
        state = {
            "schema_version": 1, "run_id": args.run_id, "base_sha": base_sha,
            "head_sha": head_sha, "diff_sha256": hashlib.sha256(diff.encode("utf-8")).hexdigest(),
            "touched_files": touched, "test_log_sha256": test_log_sha, "environment_check_sha256": drift_sha,
            "pytest_exit_code": pytest.returncode, "stability_check_enabled": args.stability_check, "stability_runs": stability_runs, "promotion_eligible": bool(args.stability_check and stability_passed and pytest.returncode == 0), "tamper_checker_version": CHECKER_VERSION,
            "quarantine_observation": {"status": quarantine_status, "exit_code": quarantine.returncode, "log_sha256": hashlib.sha256(quarantine_log.encode("utf-8")).hexdigest(), "blocking": False, "feeds_main_gate": False},
            "tamper_status": tamper["status"], "decision": "PASS" if passed else "HALT",
            "reason": "all_local_checks_passed" if passed else "pytest_or_tamper_check_failed",
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        atomic_json(args.state_file, state)
        if not passed:
            print("[L1 HALT] " + state["reason"], file=sys.stderr)
            return 1
        if args.stability_check:
            receipt = {
                "schema_version": 1, "receipt_type": "l1_stability_promotion_attestation",
                "run_id": args.run_id, "base_sha": base_sha, "head_sha": head_sha,
                "diff_sha256": state["diff_sha256"], "touched_files": touched,
                "pytest_exit_code": 0, "test_log_sha256": test_log_sha, "environment_check_sha256": drift_sha,
                "stability_check_enabled": True, "stability_runs": stability_runs,
                "promotion_eligible": True,
                "tamper_checker_version": CHECKER_VERSION, "tamper_status": "CLEAR",
                "l1_decision": "PASS", "issued_at": datetime.now(timezone.utc).isoformat(),
                "authority": {"merge": False, "patch": False, "dispatch": False, "deploy": False},
            }
            atomic_json(args.attestation_file, receipt)
            print("[L1 PASS] stability promotion attestation created; no merge or execution authority granted")
        else:
            print("[L1 PASS] fast local pre-gate passed; promotion attestation not issued")
        return 0
    except Exception as exc:
        state["reason"] = type(exc).__name__ + ":" + str(exc)[:240]
        atomic_json(args.state_file, state)
        print("[L1 HALT] " + state["reason"], file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

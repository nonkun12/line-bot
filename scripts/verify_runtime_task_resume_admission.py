"""Fail-closed proof for restoring one run-local policy-admitted task for review."""
from __future__ import annotations
import argparse, hashlib, json, re
from pathlib import Path
from typing import Any

REPOSITORY = "nonkun12/line-bot"
WORKFLOW = ".github/workflows/distributed-autonomous-loop.yml"
TASK_RE = re.compile(r"^review-coverage-gap-[a-f0-9]{10}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
POLICY_VERSION = "test-only-append-v1"

def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"unreadable evidence: {path.name}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"invalid evidence object: {path.name}")
    return value

def verify_runtime_task_admission(*, task_id: str, expected_failure_run_id: int, failure_run: dict[str, Any],
        failure_log: str, durable_state: dict[str, Any], artifact_dir: str | Path) -> dict[str, Any]:
    if not TASK_RE.fullmatch(task_id):
        raise ValueError("runtime task ID is not an admitted review-gap ID")
    repository = failure_run.get("repository")
    if (failure_run.get("path") != WORKFLOW or failure_run.get("conclusion") != "failure"
        or failure_run.get("event") not in {"workflow_dispatch", "schedule"}
        or not isinstance(repository, dict) or repository.get("full_name") != REPOSITORY
        or type(failure_run.get("id")) is not int or failure_run.get("id") != expected_failure_run_id\n        or type(failure_run.get("run_attempt")) is not int
        or failure_run["run_attempt"] < 1 or not SHA_RE.fullmatch(failure_run.get("head_sha", ""))):
        raise ValueError("failure run provenance is invalid")
    recovery = durable_state.get("recovery_ai")
    records = recovery.get("tasks") if isinstance(recovery, dict) else None
    record = records.get(task_id) if isinstance(records, dict) else None
    if not isinstance(record, dict) or record.get("held") is not True:
        raise ValueError("exact task is not durably held")
    fingerprint = record.get("last_fingerprint")
    if not isinstance(fingerprint, str) or not FINGERPRINT_RE.fullmatch(fingerprint):
        raise ValueError("durable failure fingerprint is invalid")
    if f"MINIMAL_LOOP:HALT task={task_id}" not in failure_log or fingerprint not in failure_log:
        raise ValueError("failure log does not bind exact held task and fingerprint")
    root = Path(artifact_dir)
    admission = _json(root / "autonomous-loop-policy-admission.json")
    queue = _json(root / "autonomous-loop-policy-runtime-queue.json")
    catalog_path = root / "autonomous-loop-policy-runtime-catalog.json"
    try:
        catalog_bytes = catalog_path.read_bytes()
    except OSError as exc:
        raise ValueError("runtime policy catalog artifact missing") from exc
    digest = hashlib.sha256(catalog_bytes).hexdigest()
    if (admission.get("status") != "POLICY_ADMITTED" or admission.get("version") != 1
        or admission.get("policy_version") != POLICY_VERSION or admission.get("admitted_task_id") != task_id
        or admission.get("base_sha") != failure_run["head_sha"]
        or admission.get("admitted_catalog_sha256") != digest
        or admission.get("execution_scope") != "one_test_file_append_only"
        or admission.get("persistent_catalog_modified") is not False
        or admission.get("durable_state_modified") is not False
        or admission.get("held_tasks_resumed") is not False):
        raise ValueError("runtime policy admission provenance is invalid")
    tasks = queue.get("tasks")
    if not isinstance(tasks, list):
        raise ValueError("runtime queue schema invalid")
    matches = [x for x in tasks if isinstance(x, dict) and x.get("id") == task_id]
    if len(matches) != 1:
        raise ValueError("runtime queue must contain exactly one matching task")
    task = matches[0]
    catalog = _json(catalog_path)
    catalog_tasks = catalog.get("tasks")
    cm = [x for x in catalog_tasks if isinstance(x, dict) and x.get("id") == task_id] if isinstance(catalog_tasks, list) else []
    if len(cm) != 1:
        raise ValueError("runtime catalog must contain exactly one matching task")
    ct = cm[0]
    instruction, paths = task.get("instruction"), task.get("allowed_paths")
    expected_path = admission.get("admitted_allowed_path")
    if (task.get("execution_approved") is not True or ct.get("execution_approved") is not True
        or not isinstance(instruction, str)
        or not instruction.startswith(f"自律ポリシー {POLICY_VERSION} による限定テストタスクです。")
        or not isinstance(paths, list) or paths != [expected_path]
        or ct.get("instruction") != instruction or ct.get("allowed_paths") != paths
        or expected_path != "tests/test_line_development_worker_v2.py"
        or "新しいpytest test関数を1つだけ追記してください。" not in instruction
        or "実装コード・workflow・catalog・stateは禁止。" not in instruction
        or "マージ、デプロイは禁止。" not in instruction):
        raise ValueError("runtime task instruction or path scope is invalid")
    return {"version": queue.get("version", 1), "tasks": [task]}

def main() -> int:
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--task-id",required=True); p.add_argument("--failure-run-id",required=True,type=int); p.add_argument("--failure-run-file",required=True)
    p.add_argument("--failure-log-file",required=True); p.add_argument("--state-file",required=True)
    p.add_argument("--artifact-dir",required=True); p.add_argument("--output-queue",required=True)
    a=p.parse_args()
    try:
        result=verify_runtime_task_admission(task_id=a.task_id,expected_failure_run_id=a.failure_run_id,failure_run=_json(Path(a.failure_run_file)),
            failure_log=Path(a.failure_log_file).read_text(encoding="utf-8"),
            durable_state=_json(Path(a.state_file)),artifact_dir=a.artifact_dir)
        Path(a.output_queue).write_text(json.dumps(result,ensure_ascii=False,sort_keys=True)+"\n",encoding="utf-8")
    except (OSError,UnicodeError,ValueError) as exc:
        print(f"Runtime resume admission blocked: {exc}"); return 1
    print("RUNTIME_TASK_ADMISSION_VERIFIED: exact task only; no HOLD or execution authority changed.")
    return 0

if __name__=="__main__": raise SystemExit(main())

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from scripts.run_distributed_loop_recovery import run_recovery


def _fixtures(tmp_path, *, status="FAIL", category="test_regression", **changes):
    results = tmp_path / "results.jsonl"
    state = tmp_path / "recovery.json"
    catalog = tmp_path / "catalog.json"
    task_id = "task-auto-repair"
    row = {"task_id": task_id, "status": status, "exit_code": 1, "failure_reason": "sanitized"}
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    record = {
        "last_decision_action": "REPAIR_ONCE",
        "last_category": category,
        "same_fingerprint_attempts": 1,
        "last_fingerprint": "a" * 64,
        "held": False,
        "resume_requires_review": False,
    }
    record.update(changes.pop("record_changes", {}))
    state.write_text(json.dumps({
        "schema_version": 1,
        "tasks": {task_id: record},
        "checkpoint": None,
    }), encoding="utf-8")
    patch = (
        "--- a/tests/test_example.py\n"
        "+++ b/tests/test_example.py\n"
        "@@ -1 +1,2 @@\n"
        "-value = 1\n"
        "+value = 1\n"
        "+assert value == 1\n"
    )
    task = {
        "id": task_id,
        "execution_approved": True,
        "repair_approved": True,
        "repair_patch": patch,
        "repair_patch_sha256": hashlib.sha256(patch.encode()).hexdigest(),
        "allowed_paths": ["tests/test_example.py"],
        "instruction": "Repair the approved regression.",
    }
    task.update(changes.pop("task_changes", {}))
    catalog.write_text(json.dumps({"tasks": [task]}), encoding="utf-8")
    return results, state, catalog, task_id


def test_runs_only_catalog_approved_repair_and_sets_review_barrier(tmp_path):
    results, state, catalog, task_id = _fixtures(tmp_path)
    calls = []

    def repair_runner(*args, **kwargs):
        calls.append((args, kwargs))
        return {
            "status": "REPAIR_VERIFIED",
            "changed_paths": ["tests/test_example.py"],
            "hold_clear_authorized": False,
            "resume_authorized": False,
        }

    result = run_recovery(results, state, catalog, repair_runner=repair_runner)
    assert result["status"] == "REPAIR_VERIFIED"
    assert result["recovery_state_review_required"] is True
    assert result["hold_clear_authorized"] is False
    assert result["resume_authorized"] is False
    assert len(calls) == 1
    persisted = json.loads(state.read_text(encoding="utf-8"))
    assert persisted["tasks"][task_id]["resume_requires_review"] is True



def test_runs_one_catalog_approved_repair_for_timeout(tmp_path):
    results, state, catalog, _ = _fixtures(tmp_path, status="TIMEOUT", category="timeout")
    calls = []

    def repair_runner(*args, **kwargs):
        calls.append((args, kwargs))
        return {
            "status": "REPAIR_VERIFIED",
            "changed_paths": ["tests/test_example.py"],
            "hold_clear_authorized": False,
            "resume_authorized": False,
        }

    result = run_recovery(results, state, catalog, repair_runner=repair_runner)
    assert result["status"] == "REPAIR_VERIFIED"
    assert result["recovery_state_review_required"] is True
    assert result["hold_clear_authorized"] is False
    assert result["resume_authorized"] is False
    assert len(calls) == 1

def test_skips_without_separate_repair_approval(tmp_path):
    results, state, catalog, _ = _fixtures(
        tmp_path, task_changes={"repair_approved": False}
    )
    calls = []
    result = run_recovery(
        results, state, catalog,
        repair_runner=lambda *a, **k: calls.append(True),
    )
    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "separate_catalog_repair_approval_or_verified_local_model_missing"
    assert calls == []


def test_skips_when_result_failure_code_differs_from_recovery_state(tmp_path):
    results, state, catalog, task_id = _fixtures(tmp_path)
    row = json.loads(results.read_text(encoding="utf-8"))
    row["failure_code"] = "invalid_change_count"
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    recovery = json.loads(state.read_text(encoding="utf-8"))
    recovery["tasks"][task_id]["last_failure_code"] = "invalid_change"
    state.write_text(json.dumps(recovery), encoding="utf-8")
    calls = []

    result = run_recovery(
        results, state, catalog,
        repair_runner=lambda *a, **k: calls.append(True),
    )

    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "recovery_failure_code_mismatch"
    assert calls == []


def test_skips_when_failure_code_category_disagrees_with_recovery_strategy(tmp_path):
    results, state, catalog, task_id = _fixtures(tmp_path)
    row = json.loads(results.read_text(encoding="utf-8"))
    row["failure_code"] = "invalid_change_count"
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    recovery = json.loads(state.read_text(encoding="utf-8"))
    record = recovery["tasks"][task_id]
    record["last_failure_code"] = "invalid_change_count"
    record["last_category"] = "test_regression"
    state.write_text(json.dumps(recovery), encoding="utf-8")
    calls = []

    result = run_recovery(
        results, state, catalog,
        repair_runner=lambda *a, **k: calls.append(True),
    )

    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "recovery_failure_code_category_mismatch"
    assert calls == []


def test_skips_held_or_repeated_failure(tmp_path):
    results, state, catalog, _ = _fixtures(
        tmp_path, record_changes={"held": True}
    )
    result = run_recovery(results, state, catalog, repair_runner=lambda *a, **k: {})
    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "recovery_ai_did_not_authorize_repair"


def test_blocks_patch_result_without_independent_verification(tmp_path):
    results, state, catalog, _ = _fixtures(tmp_path)
    result = run_recovery(
        results, state, catalog,
        repair_runner=lambda *a, **k: {"status": "BLOCKED", "reason_code": "rea_failed"},
    )
    assert result["status"] == "BLOCKED"
    assert result["hold_clear_authorized"] is False
    assert result["resume_authorized"] is False


def test_skips_queue_and_control_outcomes(tmp_path):
    results, state, catalog, _ = _fixtures(tmp_path, status="BLOCKED")
    result = run_recovery(results, state, catalog, repair_runner=lambda *a, **k: {})
    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "task_failure_not_repairable"


def test_patch_hash_mismatch_never_calls_repair(tmp_path):
    results, state, catalog, _ = _fixtures(tmp_path, task_changes={"repair_patch_sha256": "0" * 64})
    calls = []
    result = run_recovery(results, state, catalog, repair_runner=lambda *a, **k: calls.append(True))
    assert result["status"] == "SKIPPED"
    assert calls == []



def test_skips_malformed_repair_counter_and_non_test_scope(tmp_path):
    results, state, catalog, _ = _fixtures(
        tmp_path, record_changes={"same_fingerprint_attempts": True}
    )
    result = run_recovery(results, state, catalog, repair_runner=lambda *a, **k: {})
    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "recovery_ai_did_not_authorize_repair"

    results, state, catalog, _ = _fixtures(
        tmp_path, task_changes={"allowed_paths": ["core/runtime.py"]}
    )
    result = run_recovery(results, state, catalog, repair_runner=lambda *a, **k: {})
    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "separate_catalog_repair_approval_or_verified_local_model_missing"


def test_invalid_task_failure_stays_held_and_never_invokes_repair(tmp_path):
    results, state, catalog, task_id = _fixtures(
        tmp_path,
        category="invalid_task",
        record_changes={
            "last_decision_action": "HOLD",
            "held": True,
            "last_failure_code": "invalid_task",
        },
    )
    row = json.loads(results.read_text(encoding="utf-8"))
    row["failure_code"] = "invalid_task"
    results.write_text(json.dumps(row) + "\n", encoding="utf-8")
    calls = []

    result = run_recovery(
        results, state, catalog,
        repair_runner=lambda *a, **k: calls.append(True),
    )

    assert result["status"] == "SKIPPED"
    assert result["reason_code"] == "recovery_ai_did_not_authorize_repair"
    assert calls == []
    persisted = json.loads(state.read_text(encoding="utf-8"))
    assert persisted["tasks"][task_id]["held"] is True
    assert persisted["tasks"][task_id]["last_decision_action"] == "HOLD"


def test_missing_or_corrupt_evidence_fails_closed_without_repair(tmp_path):
    results, state, catalog, _ = _fixtures(tmp_path)
    calls = []
    results.unlink()
    result = run_recovery(results, state, catalog, repair_runner=lambda *a, **k: calls.append(True))
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "recovery_evidence_unreadable"
    assert calls == []

    results.write_text("{not-json}\n", encoding="utf-8")
    result = run_recovery(results, state, catalog, repair_runner=lambda *a, **k: calls.append(True))
    assert result["status"] == "BLOCKED"
    assert result["reason_code"] == "recovery_evidence_unreadable"
    assert calls == []

def test_workflow_is_main_only_and_keeps_all_control_gates():
    from pathlib import Path

    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "distributed-loop-auto-recovery.yml"
    ).read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "source_run_id:" in workflow
    assert "source_sha:" in workflow
    assert "name: minimal-autonomous-loop-${{ steps.source_identity.outputs.source_run_id }}" in workflow
    assert "run-id: ${{ steps.source_identity.outputs.source_run_id }}" in workflow
    assert "workflow_run:" not in workflow
    assert 'run.get("workflow_id") != workflow.get("id")' in workflow
    assert 'run.get("head_branch") != "main"' in workflow
    assert 'head_repository.get("full_name") != repository' in workflow
    assert "Wait for exact source Loop run to finish" in workflow
    assert "evaluate_global_hold_issue" in workflow
    assert "get_status(" in workflow
    assert "local_stop_active(" in workflow
    assert "Persist mandatory post-repair review barrier" in workflow
    assert "Open a PR for the independently verified repair" in workflow
    assert "auto-merge/deploy: not performed" in workflow
    assert "Recovery AI outcome" in workflow
    assert 'status not in {"SKIPPED", "REPAIR_VERIFIED", "BLOCKED"}' in workflow
    assert "Report final Recovery AI outcome" in workflow
    assert "FINAL_RECOVERY_STATUS=" in workflow
    # Downloaded artifacts must live outside the checkout so the strict clean-worktree guard
    # does not reject the recovery workflow because of its own evidence directory.
    assert "path: ${{ runner.temp }}/recovery-evidence" in workflow
    assert "RECOVERY_EVIDENCE_DIR: ${{ runner.temp }}/recovery-evidence" in workflow
    assert 'Path(os.environ["RECOVERY_EVIDENCE_DIR"])' in workflow
    assert "recovery-evidence/minimal-autonomous-loop.jsonl" not in workflow


def test_failed_loop_dispatches_recovery_only_after_uploading_exact_evidence():
    from pathlib import Path

    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "distributed-autonomous-loop.yml"
    ).read_text(encoding="utf-8")
    upload = workflow.index("      - name: Upload durable run evidence")
    dispatch = workflow.index("      - name: Dispatch bounded Recovery AI for failed Loop")
    assert dispatch > upload
    dispatch_block = workflow[dispatch:]
    assert "steps.upload_durable_evidence.outcome == 'success'" in dispatch_block
    assert "RECOVERY_DISPATCH=SKIPPED" in dispatch_block
    assert 'row.get("status") not in {"FAIL", "TIMEOUT"}' in dispatch_block
    assert 'record.get("last_decision_action") != "REPAIR_ONCE"' in dispatch_block
    assert "source_sha_mismatch" in dispatch_block
    assert "gh workflow run distributed-loop-auto-recovery.yml" in dispatch_block
    assert 'source_run_id="$SOURCE_RUN_ID"' in dispatch_block
    assert 'source_sha="$SOURCE_SHA"' in dispatch_block
    assert 'source_run_attempt="$GITHUB_RUN_ATTEMPT"' in dispatch_block


def test_cli_entrypoint_resolves_scripts_package_when_executed_by_path(tmp_path):
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    results = tmp_path / "results.jsonl"
    state = tmp_path / "recovery.json"
    catalog = tmp_path / "catalog.json"
    results.write_text("", encoding="utf-8")
    state.write_text(json.dumps({"tasks": {}}), encoding="utf-8")
    catalog.write_text(json.dumps({"tasks": []}), encoding="utf-8")

    completed = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts" / "run_distributed_loop_recovery.py"),
            "--results", str(results),
            "--recovery-state", str(state),
            "--catalog", str(catalog),
            "--repo-root", str(repo_root),
            "--output", str(tmp_path / "result.json"),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stderr + completed.stdout
    assert "ModuleNotFoundError" not in completed.stderr
    assert '"reason_code": "single_task_failure_required"' in completed.stdout



def test_end_to_end_recovery_dispatch_binds_upstream_identity_and_terminal_failure():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    upstream = (root / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    recovery = (root / ".github" / "workflows" / "distributed-loop-auto-recovery.yml").read_text(encoding="utf-8")

    # The upstream dispatcher must be the canonical Loop workflow, have Actions
    # write permission, and dispatch only for the exact failed task + Recovery AI
    # one-shot decision after its durable evidence upload.
    assert "name: Distributed Autonomous Development Loop" in upstream
    assert "permissions:\n  actions: write" in upstream
    upload = upstream.index("      - name: Upload durable run evidence")
    dispatch = upstream.index("      - name: Dispatch bounded Recovery AI for failed Loop")
    assert dispatch > upload
    dispatch_block = upstream[dispatch:]
    assert "env.TRIGGER_MODE == 'normal'" in dispatch_block
    assert "steps.upload_durable_evidence.outcome == 'success'" in dispatch_block
    assert 'row.get("status") not in {"FAIL", "TIMEOUT"}' in dispatch_block
    assert 'record.get("last_decision_action") != "REPAIR_ONCE"' in dispatch_block
    assert "gh workflow run distributed-loop-auto-recovery.yml" in dispatch_block
    assert 'SOURCE_RUN_ID: ${{ github.run_id }}' in dispatch_block
    assert 'SOURCE_SHA: ${{ github.sha }}' in dispatch_block
    assert 'source_run_id="$SOURCE_RUN_ID"' in dispatch_block
    assert 'source_sha="$SOURCE_SHA"' in dispatch_block

    # The dispatched workflow must bind the request back to the canonical
    # upstream workflow, repository, main branch, exact SHA, and terminal FAIL.
    assert "name: Distributed Loop Bounded Auto-Recovery" in recovery
    assert "workflow_dispatch:" in recovery
    assert 'run.get("workflow_id") != workflow.get("id")' in recovery
    assert 'run.get("head_branch") != "main"' in recovery
    assert 'head_repository.get("full_name") != repository' in recovery
    assert 'run.get("head_sha") != source_sha' in recovery
    assert 'run.get("status") not in {"in_progress", "completed"}' in recovery
    assert '(run.get("status") == "completed" and run.get("conclusion") != "failure")' in recovery
    assert "Wait for exact source Loop run to finish" in recovery
    assert 'if [ "$conclusion" != "failure" ]; then' in recovery
    assert 'if [ "$observed_sha" != "$SOURCE_SHA" ] || [ "$observed_attempt" != "$SOURCE_RUN_ATTEMPT" ]; then' in recovery
    assert 'run-id: ${{ steps.source_identity.outputs.source_run_id }}' in recovery
    assert 'name: minimal-autonomous-loop-${{ steps.source_identity.outputs.source_run_id }}-${{ steps.source_identity.outputs.source_run_attempt }}' in recovery



def test_allows_local_lfm3_without_static_patch_but_requires_repair_approval(tmp_path):
    results, state, catalog, task_id = _fixtures(tmp_path)
    data = json.loads(catalog.read_text(encoding="utf-8"))
    data["tasks"][0].pop("repair_patch")
    data["tasks"][0].pop("repair_patch_sha256")
    catalog.write_text(json.dumps(data), encoding="utf-8")
    calls = []
    result = run_recovery(
        results, state, catalog,
        env={"LOCAL_MODEL_INFERENCE_VERIFIED": "true"},
        repair_runner=lambda *a, **k: calls.append((a, k)) or {
            "status": "REPAIR_VERIFIED", "changed_paths": ["tests/test_example.py"]
        },
    )
    assert result["status"] == "REPAIR_VERIFIED"
    assert len(calls) == 1

    data["tasks"][0]["repair_approved"] = False
    catalog.write_text(json.dumps(data), encoding="utf-8")
    calls.clear()
    result = run_recovery(
        results, state, catalog,
        env={"LOCAL_MODEL_INFERENCE_VERIFIED": "true"},
        repair_runner=lambda *a, **k: calls.append(True),
    )
    assert result["status"] == "SKIPPED"
    assert calls == []


def test_signed_retry_signer_uses_separate_reviewed_environment_and_never_authorizes_retry():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "orca-recovery-signed-admission.yml"
    ).read_text(encoding="utf-8")
    assert "environment: orca-recovery-admission" in workflow
    assert 'rule.get("type") == "required_reviewers"' in workflow
    assert "recovery_signing_environment_required_reviewers_missing" in workflow
    assert "ORCA_RECOVERY_APPROVAL_PRIVATE_KEY_PEM" in workflow
    assert "ORCA_RECOVERY_APPROVAL_PUBLIC_KEYS_JSON" in workflow
    assert "ORCA_RECOVERY_APPROVAL_KEY_ID" in workflow
    assert "ORCA_APPROVAL_PRIVATE_KEY_PEM" not in workflow
    assert "prepare_only=True" in workflow
    assert "source_bindings_changed_after_environment_approval" in workflow
    assert "verify_signed_retry_admission" in workflow
    assert "distributed-loop-auto-recovery.yml" in workflow
    assert "Retry, dispatch, patch, HOLD clear, merge, deploy: **not authorized**" in workflow


def test_recovery_repair_runtime_uses_local_gemma_litert_without_ollama():
    workflow = (
        Path(__file__).resolve().parents[1]
        / ".github" / "workflows" / "distributed-loop-auto-recovery.yml"
    ).read_text(encoding="utf-8").lower()
    assert "lfm3" not in workflow
    assert "ollama" not in workflow
    assert 'litert-lm==0.21.0' in workflow
    assert "gemma4-e2b" in workflow
    assert "local_model_provider=litert-lm" in workflow
    assert "stop local gemma 4 e2b litert-lm repair runtime" in workflow

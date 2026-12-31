import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

import pytest

from scripts.rea_success_examples_state import import_state, export_state, record_verified


def test_durable_example_round_trip_and_verified_only(tmp_path):
    from scripts.rea_rag import build_successful_few_shot_context
    db = tmp_path / "rag.sqlite3"
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"rea_success_examples": [{
        "task_id": "old-task", "evidence_sha256": "a" * 64,
        "instruction": "Add a safe guard", "patch_output": "if x is None: return False",
    }]}), encoding="utf-8")
    assert import_state(state, db, "distributed-loop") == 1
    context = build_successful_few_shot_context(db, namespace="distributed-loop", task_id="next-task")
    assert "Add a safe guard" in context
    exported = tmp_path / "export.json"
    assert export_state(db, exported, "distributed-loop") == 1
    assert json.loads(exported.read_text(encoding="utf-8"))["records"][0]["task_id"] == "old-task"


def test_record_requires_exact_rea_pass_and_patch(tmp_path):
    db = tmp_path / "rag.sqlite3"
    catalog, results = tmp_path / "catalog.json", tmp_path / "results.jsonl"
    verification, patch = tmp_path / "verification.json", tmp_path / "patch.diff"
    catalog.write_text(json.dumps({"tasks": [{"id": "known-task", "instruction": "Add guard"}]}), encoding="utf-8")
    results.write_text(json.dumps({"task_id": "known-task", "status": "PASS"}) + "\n", encoding="utf-8")
    patch.write_text("diff --git a/a.py b/a.py\n+pass\n", encoding="utf-8")
    verification.write_text(json.dumps({"status": "VERIFIED_PENDING_REVIEW",
        "reason_code": "exact_sha_verification_passed_review_required", "candidate_sha": "b" * 40,
        "execution_authorized": False, "patch_authorized": False}), encoding="utf-8")
    assert record_verified(db, "distributed-loop", catalog, results, verification, patch)
    verification.write_text(json.dumps({"status": "BLOCKED", "candidate_sha": "b" * 40}), encoding="utf-8")
    assert not record_verified(db, "distributed-loop", catalog, results, verification, patch)


def test_example_import_rejects_oversized_or_malformed_records(tmp_path):
    state, db = tmp_path / "state.json", tmp_path / "rag.sqlite3"
    state.write_text(json.dumps({"rea_success_examples": [{"task_id": "x", "evidence_sha256": "c" * 64,
        "instruction": "x" * 4001, "patch_output": "pass"}]}), encoding="utf-8")
    with pytest.raises(ValueError):
        import_state(state, db, "distributed-loop")


def test_distributed_loop_rea_export_uses_valid_shell_continuations_and_db():
    workflow = (ROOT / ".github" / "workflows" / "distributed-autonomous-loop.yml").read_text(encoding="utf-8")
    start = workflow.index("- name: Export worker examples after verified REA recording")
    end = workflow.index("- name: Reconcile legacy finalized task after independent REA verification", start)
    step = workflow[start:end]
    assert "python -m scripts.rea_success_examples_state --mode export \\\n" in step
    assert "--output /tmp/rea-success-examples-state.json \\\n" in step
    assert '--db "$RECOVERY_RAG_DB_PATH" --namespace "$RECOVERY_RAG_NAMESPACE"' in step
    assert " --mode export \\\\\n" not in step

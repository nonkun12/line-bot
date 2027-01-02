from __future__ import annotations

import ast
import hashlib
from pathlib import Path

from scripts.autonomous_task_target_allowlist import TARGETS
from scripts.autonomous_test_task_admission import _imports_source_function, build_policy_admission


def _inputs(tmp_path: Path):
    source_path, test_path = TARGETS[0]
    source = tmp_path / source_path
    test = tmp_path / test_path
    source.parent.mkdir(parents=True, exist_ok=True)
    test.parent.mkdir(parents=True, exist_ok=True)
    source_text = "def target(value):\n    return value\n"
    module = source_path.removesuffix(".py").replace("/", ".")
    test_text = f"from {module} import target\n\ndef test_existing():\n    assert True\n"
    source.write_text(source_text, encoding="utf-8")
    test.write_text(test_text, encoding="utf-8")
    task_id = "review-coverage-gap-" + hashlib.sha256(
        f"{source_path}:target".encode("utf-8")
    ).hexdigest()[:10]
    fingerprint = hashlib.sha256(
        f"{source_path}\0target\0{1}\0"
        f"{hashlib.sha256(source_text.encode()).hexdigest()}\0"
        f"{hashlib.sha256(test_text.encode()).hexdigest()}".encode()
    ).hexdigest()
    report = {
        "status": "REVIEW_REQUIRED",
        "candidate_count": 1,
        "safety": {
            "read_only": True,
            "requires_human_review": True,
            "candidates_executable": False,
        },
        "candidates": [{
            "id": task_id,
            "target_test": test_path,
            "source_function": "target",
            "evidence": f"{source_path}:1",
            "fingerprint": fingerprint,
            "status": "REVIEW_REQUIRED",
        }],
    }
    queue = {"max_tasks_per_run": 4, "tasks": []}
    catalog = {"max_additions_per_run": 4, "tasks": []}
    state = {
        "completed": [],
        "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": {}},
    }
    return report, queue, catalog, state, task_id, test_path


def test_unreviewed_candidate_remains_review_only_and_is_not_admitted(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "human_review_required_for_new_candidate"
    assert result["report"]["review_required_candidate_id"] == task_id
    assert result["report"]["execution_queue_cleared"] is False
    assert result["report"]["held_tasks_resumed"] is False
    assert result["report"]["durable_state_modified"] is False
    assert result["report"]["persistent_catalog_modified"] is False
    assert result["queue"]["tasks"] == []
    assert result["catalog"]["tasks"] == []
    assert result["review_report"]["status"] == "REVIEW_REQUIRED"
    assert result["review_report"]["candidates"][0]["id"] == task_id
    assert not any(item.get("execution_approved") is True for item in result["catalog"]["tasks"])
    assert catalog["tasks"] == []
    assert queue["tasks"] == []
    assert state["completed"] == []
    assert result["report"]["persistent_catalog_modified"] is False
    assert result["report"]["durable_state_modified"] is False


def test_existing_queue_prevents_policy_admission(tmp_path):
    report, queue, catalog, state, task_id, _ = _inputs(tmp_path)
    queue["tasks"] = [{"id": "already-approved", "instruction": "run", "allowed_paths": ["tests/test_agent_events.py"]}]
    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "existing_approved_queue_has_priority"
    assert result["queue"]["tasks"][0]["id"] == "already-approved"
    assert catalog["tasks"] == []


def test_recovery_record_prevents_re_admission(tmp_path):
    report, queue, catalog, state, task_id, _ = _inputs(tmp_path)
    state["recovery_ai"]["tasks"][task_id] = {"held": True, "resume_requires_review": False}
    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "no_candidate_passed_current_source_and_state_validation"
    assert result["report"]["candidate_rejections"] == [
        {"id": task_id, "reason": "candidate_already_registered:recovery_held_or_review_gated"}
    ]
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_goal_autopilot_held_task_is_never_re_admitted(tmp_path):
    report, queue, catalog, state, task_id, _ = _inputs(tmp_path)
    state["goal_autopilot"] = {
        "tasks": [{"task_id": task_id, "status": "HELD"}],
    }

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_malformed_goal_autopilot_state_fails_closed(tmp_path):
    report, queue, catalog, state, _, _ = _inputs(tmp_path)
    state["goal_autopilot"] = {"tasks": "not-a-list"}

    import pytest
    with pytest.raises(ValueError, match="goal_autopilot_state_invalid"):
        build_policy_admission(report, queue, catalog, state, tmp_path)


def test_stale_fingerprint_is_not_admitted(tmp_path):
    report, queue, catalog, state, _, _ = _inputs(tmp_path)
    report["candidates"][0]["fingerprint"] = "0" * 64
    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["candidate_rejections"] == [
        {"id": report["candidates"][0]["id"], "reason": "candidate_fingerprint_stale"}
    ]
    assert result["report"]["candidate_rejection_count"] == 1
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def _reviewed_reentry_inputs(tmp_path: Path):
    source_path = "scripts/line_development_worker_v2.py"
    test_path = "tests/test_line_development_worker_v2.py"
    source_text = "def has_python_compile_failure(value):\n    return value\n"
    module = source_path.removesuffix(".py").replace("/", ".")
    test_text = f"from {module} import has_python_compile_failure\n\ndef test_existing_worker_behavior():\n    assert True\n"
    source = tmp_path / source_path
    test = tmp_path / test_path
    source.parent.mkdir(parents=True, exist_ok=True)
    test.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(source_text, encoding="utf-8")
    test.write_text(test_text, encoding="utf-8")
    task_id = "review-coverage-gap-14d64a3a45"
    fingerprint = hashlib.sha256(
        f"{source_path}\0has_python_compile_failure\0{1}\0"
        f"{hashlib.sha256(source_text.encode()).hexdigest()}\0"
        f"{hashlib.sha256(test_text.encode()).hexdigest()}".encode()
    ).hexdigest()
    report = {
        "status": "REVIEW_REQUIRED",
        "candidate_count": 1,
        "safety": {
            "read_only": True,
            "requires_human_review": True,
            "candidates_executable": False,
        },
        "candidates": [{
            "id": task_id,
            "target_test": test_path,
            "source_function": "has_python_compile_failure",
            "evidence": f"{source_path}:1",
            "fingerprint": fingerprint,
            "status": "REVIEW_REQUIRED",
        }],
    }
    queue = {"max_tasks_per_run": 4, "tasks": []}
    catalog = {"max_additions_per_run": 4, "tasks": []}
    state = {
        "completed": [],
        "recovery_ai": {
            "schema_version": 1,
            "checkpoint": {},
            "tasks": {
                task_id: {
                    "consecutive_failures": 0,
                    "fingerprints": ["b" * 64],
                    "held": False,
                    "hold_category": "invalid_task",
                    "hold_reason": "non_repairable_failure",
                    "last_decision_action": "HOLD",
                    "last_decision_reason": "non_repairable_failure",
                    "last_fingerprint": "b" * 64,
                    "resume_requires_review": False,
                    "resume_reviewed_at": "2026-12-09T11:27:53.289242+00:00",
                    "resume_reviewed_evidence_status": "VERIFIED",
                    "resume_reviewed_repair_sha": "c1a5a83cf631e2d2065342fbb1815cfbf910507d",
                    "resume_reviewed_failure_run_id": 48227906614,
                    "resume_reviewed_pytest_run_id": 48249557525,
                    "resume_reviewed_rea_run_id": 48249891484,
                    "resumed_at": "2026-12-09T08:51:11.458549+00:00",
                    "same_fingerprint_attempts": 1,
                    "updated_at": "2026-12-09T04:26:31.579884+00:00",
                }
            },
        },
    }
    return report, queue, catalog, state, task_id, test_path


def test_owner_reviewed_exact_task_can_reenter_once_with_fresh_fingerprint(tmp_path):
    report, queue, catalog, state, task_id, test_path = _reviewed_reentry_inputs(tmp_path)

    result = build_policy_admission(
        report, queue, catalog, state, tmp_path, candidate_task_id=task_id
    )

    assert result["report"]["status"] == "POLICY_ADMITTED"
    assert result["report"]["admitted_task_id"] == task_id
    assert result["report"]["admitted_allowed_path"] == test_path
    assert result["queue"]["max_tasks_per_run"] == 1
    assert [item["id"] for item in result["queue"]["tasks"]] == [task_id]
    assert result["catalog"]["tasks"][0]["execution_approved"] is True
    assert result["catalog"]["tasks"][0]["allowed_paths"] == [test_path]
    assert result["report"]["durable_state_modified"] is False
    assert result["report"]["persistent_catalog_modified"] is False
    assert state["recovery_ai"]["tasks"][task_id]["held"] is False


def test_requested_reentry_id_must_match_verified_review_record(tmp_path):
    report, queue, catalog, state, _, _ = _reviewed_reentry_inputs(tmp_path)

    result = build_policy_admission(
        report, queue, catalog, state, tmp_path,
        candidate_task_id="review-coverage-gap-not-approved",
    )

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "requested_reentry_not_reviewed"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_reviewed_reentry_fails_closed_when_review_or_resume_evidence_is_invalid(tmp_path):
    invalid_records = [
        {"held": True},
        {"resume_requires_review": True},
        {"resume_reviewed_at": "not-a-timestamp"},
        {"consecutive_failures": 1},
        {"same_fingerprint_attempts": 2},
        {"last_fingerprint": "not-a-fingerprint"},
        {"resume_reviewed_repair_sha": "0" * 40},
        {"resume_reviewed_evidence_status": "MISSING"},
        {"resume_reviewed_failure_run_id": 1},
        {"resume_reviewed_pytest_run_id": 1},
        {"resume_reviewed_rea_run_id": 1},
    ]
    for index, patch in enumerate(invalid_records):
        case_root = tmp_path / str(index)
        report, queue, catalog, state, _, _ = _reviewed_reentry_inputs(case_root)
        record = state["recovery_ai"]["tasks"]["review-coverage-gap-14d64a3a45"]
        record.update(patch)
        result = build_policy_admission(report, queue, catalog, state, case_root)
        assert result["report"]["status"] == "POLICY_SKIPPED"
        assert result["queue"]["tasks"] == []
        assert catalog["tasks"] == []


def test_no_change_review_task_is_not_re_admitted_by_policy(tmp_path):
    report, queue, catalog, state, task_id, _ = _inputs(tmp_path)
    state["no_change_review"] = [task_id]

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "no_candidate_passed_current_source_and_state_validation"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def _refresh_candidate_fingerprint(report, source_path: str, test_path: str, tmp_path: Path):
    source_text = (tmp_path / source_path).read_text(encoding="utf-8")
    test_text = (tmp_path / test_path).read_text(encoding="utf-8")
    report["candidates"][0]["fingerprint"] = hashlib.sha256(
        f"{source_path}\0target\0{1}\0"
        f"{hashlib.sha256(source_text.encode()).hexdigest()}\0"
        f"{hashlib.sha256(test_text.encode()).hexdigest()}".encode()
    ).hexdigest()


def test_dynamic_loader_attribute_call_matches_analyzer_call_semantics(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    test_text = (
        "def _load_builder():\n"
        "    return object()\n"
        "def test_dynamic_module_entrypoint():\n"
        "    builder = _load_builder()\n"
        "    builder.target()\n"
    )
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["candidate_rejections"] == [{
        "id": task_id,
        "reason": "candidate_source_function_not_imported",
    }]
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_candidate_without_exact_source_import_is_rejected(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    test_text = "def test_existing():\n    assert True\n"
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["candidate_rejections"] == [{
        "id": task_id,
        "reason": "candidate_source_function_not_imported",
    }]
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_candidate_import_from_unrelated_module_is_rejected(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    test_text = "from unrelated_module import target\n\ndef test_existing():\n    assert True\n"
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["candidate_rejections"] == [{
        "id": task_id,
        "reason": "candidate_source_function_not_imported",
    }]
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_direct_imported_target_call_remains_excluded(tmp_path):
    report, queue, catalog, state, _, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    module = source_path.removesuffix(".py").replace("/", ".")
    test_text = (
        f"from {module} import target\n"
        "def test_direct_target_call():\n"
        "    target(1)\n"
    )
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "no_candidate_passed_current_source_and_state_validation"
    assert result["queue"]["tasks"] == []


def test_invalid_candidate_ids_are_redacted_from_rejection_diagnostics(tmp_path):
    import pytest

    for invalid_id in ("arbitrary-user-input", "bad\nid", "review-coverage-gap-" + "a" * 200):
        case_root = tmp_path / str(len(invalid_id))
        report, queue, catalog, state, _, _ = _inputs(case_root)
        report["candidates"][0]["id"] = invalid_id

        result = build_policy_admission(report, queue, catalog, state, case_root)

        assert result["report"]["status"] == "POLICY_SKIPPED"
        assert result["report"]["candidate_rejections"] == [{
            "id": "unknown",
            "reason": "candidate_task_id_invalid",
        }]
        serialized = str(result["report"]["candidate_rejections"])
        assert invalid_id not in serialized



def test_package_imported_source_module_alias_is_recognized():
    source_path = "scripts/macos_kanban_obsidian_readiness.py"
    tree = ast.parse(
        "from scripts import macos_kanban_obsidian_readiness as readiness\n"
        "def test_load_env_file():\n"
        "    readiness.load_env_file('unused')\n"
    )

    assert _imports_source_function(tree, source_path, "load_env_file")


def test_package_imported_unrelated_module_is_not_recognized():
    source_path = "scripts/macos_kanban_obsidian_readiness.py"
    tree = ast.parse(
        "from scripts import unrelated_module as readiness\n"
        "def test_load_env_file():\n"
        "    readiness.load_env_file('unused')\n"
    )

    assert not _imports_source_function(tree, source_path, "load_env_file")



def test_guarded_cli_main_is_admitted_when_paired_test_runs_exact_script(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    source_text = (
        'def main():\n'
        '    return 0\n'
        'if __name__ == "__main__":\n'
        '    main()\n'
    )
    test_text = (
        'import subprocess\n'
        'def test_cli_entrypoint():\n'
        '    subprocess.run(["python", "agent_events.py"], cwd="core", check=False)\n'
    )
    (tmp_path / source_path).write_text(source_text, encoding="utf-8")
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    report["candidates"][0].update({
        "id": "review-coverage-gap-" + hashlib.sha256(
            f"{source_path}:main".encode("utf-8")
        ).hexdigest()[:10],
        "source_function": "main",
        "evidence": f"{source_path}:1",
        "fingerprint": hashlib.sha256(
            f"{source_path}\0main\0{1}\0"
            f"{hashlib.sha256(source_text.encode()).hexdigest()}\0"
            f"{hashlib.sha256(test_text.encode()).hexdigest()}".encode()
        ).hexdigest(),
    })

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "human_review_required_for_new_candidate"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_cli_basename_without_guarded_main_is_not_admitted(tmp_path):
    report, queue, catalog, state, _, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    source_text = "def main():\n    return 0\n"
    test_text = (
        'import subprocess\n'
        'def test_cli_entrypoint():\n'
        '    subprocess.run(["python", "agent_events.py"], cwd="core", check=False)\n'
    )
    (tmp_path / source_path).write_text(source_text, encoding="utf-8")
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    report["candidates"][0].update({
        "id": "review-coverage-gap-" + hashlib.sha256(
            f"{source_path}:main".encode("utf-8")
        ).hexdigest()[:10],
        "source_function": "main",
        "evidence": f"{source_path}:1",
        "fingerprint": hashlib.sha256(
            f"{source_path}\0main\0{1}\0"
            f"{hashlib.sha256(source_text.encode()).hexdigest()}\0"
            f"{hashlib.sha256(test_text.encode()).hexdigest()}".encode()
        ).hexdigest(),
    })

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["candidate_rejections"][0]["reason"] == "candidate_source_function_not_imported"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_sibling_symbol_import_from_exact_source_module_is_sufficient_for_pairing(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    module = source_path.removesuffix(".py").replace("/", ".")
    test_text = (
        f"from {module} import unrelated_helper\n"
        "def test_existing_helper():\n"
        "    assert unrelated_helper is not None\n"
    )
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "human_review_required_for_new_candidate"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_exact_importlib_loader_without_candidate_call_is_admitted(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    test_text = (
        "import importlib.util\n"
        "from pathlib import Path\n"
        "def _load_builder():\n"
        f"    path = Path(__file__).resolve().parents[1] / {source_path!r}\n"
        "    spec = importlib.util.spec_from_file_location('paired_source', path)\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(module)\n"
        "    return module\n"
        "def test_loader_setup():\n"
        "    assert _load_builder() is not None\n"
    )
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "human_review_required_for_new_candidate"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_exact_importlib_loader_call_to_candidate_is_excluded(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    test_text = (
        "import importlib.util\n"
        "from pathlib import Path\n"
        "def _load_builder():\n"
        f"    path = Path(__file__).resolve().parents[1] / {source_path!r}\n"
        "    spec = importlib.util.spec_from_file_location('paired_source', path)\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(module)\n"
        "    return module\n"
        "def test_existing_candidate_call():\n"
        "    builder = _load_builder()\n"
        "    builder.target(1)\n"
    )
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["candidate_rejections"] == [{
        "id": task_id,
        "reason": "candidate_already_referenced_by_test_ast",
    }]
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []



def test_importlib_calls_and_path_literal_unrelated_to_same_loader_are_rejected(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    test_text = (
        "import importlib.util\n"
        "def test_unrelated_importlib_calls():\n"
        "    source_path = " + repr(source_path) + "\n"
        "    spec = importlib.util.spec_from_file_location('unrelated', 'other.py')\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(module)\n"
        "    assert source_path\n"
    )
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["candidate_rejections"] == [{
        "id": task_id,
        "reason": "candidate_source_function_not_imported",
    }]
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []


def test_unrelated_attribute_call_is_not_mistaken_for_dynamic_candidate_call(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    source_path = TARGETS[0][0]
    test_text = (
        "import importlib.util\n"
        "from pathlib import Path\n"
        "def _load_builder():\n"
        f"    path = Path(__file__).resolve().parents[1] / {source_path!r}\n"
        "    spec = importlib.util.spec_from_file_location('paired_source', path)\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(module)\n"
        "    return module\n"
        "def test_unrelated_target_attribute():\n"
        "    builder = _load_builder()\n"
        "    unrelated.target(1)\n"
        "    assert builder is not None\n"
    )
    (tmp_path / test_path).write_text(test_text, encoding="utf-8")
    _refresh_candidate_fingerprint(report, source_path, test_path, tmp_path)

    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "human_review_required_for_new_candidate"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []

def test_unreviewed_candidate_never_reaches_opencode_admission(tmp_path):
    report, queue, catalog, state, task_id, _ = _inputs(tmp_path)
    result = build_policy_admission(report, queue, catalog, state, tmp_path)

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "human_review_required_for_new_candidate"
    assert result["queue"]["tasks"] == []
    assert catalog["tasks"] == []



def test_exact_task_bound_approval_admits_only_the_approved_candidate(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    unrelated_id = "review-coverage-gap-0000000000"

    result = build_policy_admission(
        report, queue, catalog, state, tmp_path,
        approved_candidate_ids=[task_id, unrelated_id],
    )

    assert result["report"]["status"] == "POLICY_ADMITTED"
    assert result["report"]["admitted_task_id"] == task_id
    assert result["report"]["admitted_allowed_path"] == test_path
    assert result["queue"]["tasks"] == [{
        "id": task_id,
        "instruction": result["catalog"]["tasks"][0]["instruction"],
        "allowed_paths": [test_path],
    }]
    assert result["catalog"]["tasks"][0]["execution_approved"] is True
    assert result["report"]["persistent_catalog_modified"] is False
    assert result["report"]["durable_state_modified"] is False
    assert result["report"]["max_tasks_per_cycle"] == 1


def test_unapproved_candidate_is_not_admitted_when_other_id_is_approved(tmp_path):
    report, queue, catalog, state, task_id, _ = _inputs(tmp_path)

    result = build_policy_admission(
        report, queue, catalog, state, tmp_path,
        approved_candidate_ids=["review-coverage-gap-0000000000"],
    )

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "no_candidate_passed_current_source_and_state_validation"
    assert result["queue"]["tasks"] == []
    assert result["catalog"]["tasks"] == []


def test_five_task_bound_approvals_are_accepted_but_only_one_candidate_is_admitted(tmp_path):
    report, queue, catalog, state, task_id, test_path = _inputs(tmp_path)
    approved_ids = [
        task_id,
        "review-coverage-gap-0000000001",
        "review-coverage-gap-0000000002",
        "review-coverage-gap-0000000003",
        "review-coverage-gap-0000000004",
    ]

    result = build_policy_admission(
        report, queue, catalog, state, tmp_path,
        approved_candidate_ids=approved_ids,
    )

    assert result["report"]["status"] == "POLICY_ADMITTED"
    assert result["report"]["admitted_task_id"] == task_id
    assert result["report"]["max_tasks_per_cycle"] == 1
    assert [item["id"] for item in result["queue"]["tasks"]] == [task_id]
    assert result["report"]["persistent_catalog_modified"] is False
    assert result["report"]["durable_state_modified"] is False


def test_more_than_five_task_bound_approvals_are_rejected(tmp_path):
    import pytest

    report, queue, catalog, state, _, _ = _inputs(tmp_path)
    approved_ids = [
        f"review-coverage-gap-{index:010x}"
        for index in range(6)
    ]

    with pytest.raises(ValueError, match="approved_candidate_ids_invalid"):
        build_policy_admission(
            report, queue, catalog, state, tmp_path,
            approved_candidate_ids=approved_ids,
        )



def _owner_reviewed_reentry_state(task_id):
    fingerprint = "4c1712bab1de8f229ec0fccb0b519af43f055a62359d0e0321f1b643fb59b0a1"
    return {
        "completed": [],
        "recovery_ai": {
            "schema_version": 1,
            "checkpoint": {},
            "tasks": {
                task_id: {
                    "consecutive_failures": 0,
                    "fingerprints": [fingerprint, fingerprint, fingerprint],
                    "held": False,
                    "hold_category": "invalid_evidence",
                    "hold_reason": "non_repairable_failure",
                    "last_category": "invalid_evidence",
                    "last_decision_action": "HOLD",
                    "last_decision_reason": "non_repairable_failure",
                    "last_fingerprint": fingerprint,
                    "resume_requires_review": False,
                    "review_state": "OWNER_REVIEWED",
                    "same_fingerprint_attempts": 3,
                    "resumed_at": "2027-01-02T01:35:33.431183+00:00",
                    "resume_reviewed_at": "2027-01-02T01:35:33.433756+00:00",
                    "updated_at": "2027-01-01T23:49:21.629789+00:00",
                    "independent_verification": {
                        "status": "VERIFIED_PENDING_REVIEW",
                        "candidate_branch": "rea-candidate/53218147290",
                        "candidate_sha": "a0636a6c205e751f3e64ffd9788469f83bdc0538",
                        "verification_run_id": 53218384116,
                        "execution_authorized": False,
                        "patch_authorized": False,
                        "hold_clear_authorized": False,
                        "recovery_ai_resume_authorized": False,
                        "merge_deploy_authorized": False,
                    },
                }
            },
        },
    }


def test_exact_owner_reviewed_rea_receipt_reenters_only_registered_task(tmp_path):
    report, queue, catalog, _, _, _ = _inputs(tmp_path)
    task_id = "review-coverage-gap-f421571328"
    test_path = "tests/test_universal_app_builder.py"
    instruction = "Append exactly one approved regression test."
    catalog["tasks"] = [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]
    state = _owner_reviewed_reentry_state(task_id)

    result = build_policy_admission(
        report, queue, catalog, state, tmp_path, candidate_task_id=task_id,
    )

    assert result["report"]["status"] == "POLICY_ADMITTED"
    assert result["report"]["reason"] == "exact_owner_reviewed_independent_rea_task_reentry"
    assert result["queue"]["tasks"] == [{
        "id": task_id,
        "instruction": instruction,
        "allowed_paths": [test_path],
    }]
    assert result["queue"]["max_tasks_per_run"] == 1
    assert result["catalog"] == catalog
    assert result["report"]["execution_queue_cleared"] is False
    assert result["report"]["held_tasks_resumed"] is False
    assert result["report"]["durable_state_modified"] is False
    assert result["report"]["persistent_catalog_modified"] is False


def test_owner_reviewed_reentry_rejects_mismatched_independent_rea_sha(tmp_path):
    report, queue, catalog, _, _, _ = _inputs(tmp_path)
    task_id = "review-coverage-gap-f421571328"
    test_path = "tests/test_universal_app_builder.py"
    catalog["tasks"] = [{
        "id": task_id,
        "instruction": "Append exactly one approved regression test.",
        "allowed_paths": [test_path],
        "execution_approved": True,
    }]
    state = _owner_reviewed_reentry_state(task_id)
    state["recovery_ai"]["tasks"][task_id]["independent_verification"]["candidate_sha"] = "0" * 40

    result = build_policy_admission(
        report, queue, catalog, state, tmp_path, candidate_task_id=task_id,
    )

    assert result["report"]["status"] == "POLICY_SKIPPED"
    assert result["report"]["reason"] == "requested_reentry_not_reviewed"
    assert result["queue"]["tasks"] == []
    assert result["catalog"] == catalog

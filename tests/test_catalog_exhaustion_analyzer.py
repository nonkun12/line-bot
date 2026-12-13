from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from scripts.catalog_exhaustion_analyzer import analyze, _planned_ids, _public_functions


def _write(path: Path, value) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _fixture(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "core" / "agent_runtime.py").write_text("def uncovered_boundary(value):\n    return value\n", encoding="utf-8")
    (root / "tests" / "test_agent_runtime.py").write_text("def test_existing():\n    assert True\n", encoding="utf-8")
    # Other allowlisted targets are absent and therefore skipped.
    catalog = _write(tmp_path / "catalog.json", {"tasks": [{"id": "known-task"}]})
    queue = _write(tmp_path / "queue.json", {"tasks": []})
    state = _write(tmp_path / "state.json", {"completed": [], "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None}})
    runtime = root / "core" / "line_development_runtime.py"
    runtime.write_text('_DETERMINISTIC_AUTONOMOUS_TASK_TARGETS = {"known-task": "tests/test_agent_runtime.py"}\n', encoding="utf-8")
    return root, catalog, queue, state, runtime


def test_analyzer_emits_review_only_candidate_without_mutating_inputs(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    before = [p.read_bytes() for p in (catalog, queue, state, runtime)]
    report = analyze(root, catalog, queue, state, runtime)
    assert report["status"] == "REVIEW_REQUIRED"
    assert report["candidate_count"] == 1
    candidate = report["candidates"][0]
    assert candidate["target_test"] == "tests/test_agent_runtime.py"
    assert candidate["evidence"] == "core/agent_runtime.py:1"
    assert candidate["status"] == "REVIEW_REQUIRED"
    assert candidate["fingerprint"]
    assert report["safety"]["candidates_executable"] is False
    assert report["catalog_ids_without_runtime_plan"] == []
    review = report["runtime_plan_review"]
    assert review["candidate_plan_gaps"] == [{
        "candidate_id": candidate["id"],
        "target_test": "tests/test_agent_runtime.py",
        "source_function": "uncovered_boundary",
        "evidence": "core/agent_runtime.py:1",
        "runtime_plan_status": "MISSING",
        "catalog_registration_status": "NOT_REGISTERED",
        "execution_authorized": False,
        "required_review": "human_review_runtime_plan_and_catalog_registration",
    }]
    assert review["catalog_task_plan_gaps"] == []
    assert review["review_only"] is True
    assert review["queue_or_catalog_mutated"] is False
    assert review["execution_authorized"] is False
    diagnostics = report["discovery_diagnostics"]
    assert diagnostics["scanned_target_pair_count"] == 1
    assert diagnostics["missing_target_pair_count"] == diagnostics["allowlisted_target_pair_count"] - 1
    assert diagnostics["symlink_target_pair_count"] == 0
    assert diagnostics["public_symbol_count"] == 1
    assert diagnostics["referenced_symbol_count"] == 0
    assert diagnostics["excluded_candidate_count"] == 0
    assert diagnostics["candidate_pool_count_before_global_cap"] == 1
    assert diagnostics["global_candidate_cap"] == 4
    assert diagnostics["global_candidate_cap_reached"] is False
    assert [p.read_bytes() for p in (catalog, queue, state, runtime)] == before


def test_analyzer_is_deterministic(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    assert analyze(root, catalog, queue, state, runtime) == analyze(root, catalog, queue, state, runtime)


def test_analyzer_reports_catalog_ids_without_plan_and_excludes_held_or_completed(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    _write(catalog, {"tasks": [{"id": "known-task"}, {"id": "missing-plan"}]})
    initial = analyze(root, catalog, queue, state, runtime)
    candidate_id = initial["candidates"][0]["id"]
    _write(state, {"completed": [candidate_id], "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None}})
    completed_report = analyze(root, catalog, queue, state, runtime)
    assert all(c["id"] != candidate_id for c in completed_report["candidates"])

    _write(state, {"completed": [], "recovery_ai": {"schema_version": 1, "tasks": {candidate_id: {"held": True}}, "checkpoint": None}})
    held_report = analyze(root, catalog, queue, state, runtime)
    assert all(c["id"] != candidate_id for c in held_report["candidates"])
    assert held_report["candidate_count"] == 0
    assert held_report["status"] == "REVIEW_REQUIRED"
    assert held_report["reason"] == "catalog_tasks_missing_runtime_plan"
    assert held_report["safety"]["requires_human_review"] is True
    assert held_report["catalog_ids_without_runtime_plan"] == ["missing-plan"]
    plan_gaps = held_report["runtime_plan_review"]["catalog_task_plan_gaps"]
    assert plan_gaps == [{
        "task_id": "missing-plan",
        "allowed_paths": [],
        "execution_approved": False,
        "runtime_plan_status": "MISSING",
        "required_review": "human_review_runtime_plan_before_queue_admission",
    }]
    assert held_report["runtime_plan_review"]["execution_authorized"] is False


def test_analyzer_skips_already_issued_candidates_and_fills_next_batch(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    code = root / "core" / "agent_runtime.py"
    names = [f"uncovered_boundary_{index}" for index in range(6)]
    code.write_text(
        "".join(f"def {name}(value):\n    return value\n\n" for name in names),
        encoding="utf-8",
    )
    marker = "<!-- autonomous-task-spec -->"
    existing = []
    for name in names[:4]:
        suffix = hashlib.sha256(f"core/agent_runtime.py:{name}".encode()).hexdigest()[:10]
        spec = {"id": f"review-coverage-gap-{suffix}"}
        existing.append({"state": "open", "body": f"{marker}\n{json.dumps(spec)}\n{marker}"})
    issues = _write(tmp_path / "existing-issues.json", existing)

    report = analyze(root, catalog, queue, state, runtime, issues)

    assert report["candidate_count"] == 2
    assert [item["source_function"] for item in report["candidates"]] == names[4:]
    assert all(item["status"] == "REVIEW_REQUIRED" for item in report["candidates"])
    assert report["discovery_diagnostics"]["candidate_pool_count_before_global_cap"] == 2
    assert report["discovery_diagnostics"]["global_candidate_cap_reached"] is False
    assert report["safety"]["candidates_executable"] is False


def test_planned_ids_include_mapping_and_explicit_plan_branches():
    source = '''
_DETERMINISTIC_AUTONOMOUS_TASK_TARGETS = {"mapped-task": "tests/test_a.py"}
def _deterministic_autonomous_test_plan(task_id, chosen):
    if task_id == "branch-task" and chosen == "tests/test_b.py":
        return {}
    return None
def unrelated(value):
    if value == "not-a-plan":
        return None
'''
    assert _planned_ids(source) == {"mapped-task", "branch-task"}


def test_analyzer_fails_closed_on_malformed_state(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    _write(state, {"completed": [], "recovery_ai": {"schema_version": 2, "tasks": {}, "checkpoint": None}})
    with pytest.raises(ValueError, match="Recovery AI state"):
        analyze(root, catalog, queue, state, runtime)


def test_candidate_id_is_stable_when_symbol_moves(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    before = analyze(root, catalog, queue, state, runtime)["candidates"][0]["id"]
    code = root / "core" / "agent_runtime.py"
    code.write_text("# moved line\ndef uncovered_boundary(value):\n    return value\n", encoding="utf-8")
    after = analyze(root, catalog, queue, state, runtime)["candidates"][0]["id"]
    assert after == before


def test_analyzer_discovers_unreferenced_agent_version_history_as_review_only(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    version_source = """\
class AgentVersionRegistry:
    def current(self, agent_name):
        return None

    def history(self, agent_name):
        return tuple(self._history.get(agent_name, ()))
"""
    version_tests = """\
def test_registry_current_and_rollback_target():
    assert registry.current("developer") is not None
    assert registry.rollback_target("developer") is not None
    registry.register(version)
"""
    (root / "core" / "agent_versioning.py").write_text(version_source, encoding="utf-8")
    (root / "tests" / "test_agent_versioning.py").write_text(version_tests, encoding="utf-8")

    report = analyze(root, catalog, queue, state, runtime)
    candidates = [item for item in report["candidates"] if item["source_function"] == "AgentVersionRegistry.history"]
    assert len(candidates) == 1
    assert candidates[0]["target_test"] == "tests/test_agent_versioning.py"
    assert candidates[0]["status"] == "REVIEW_REQUIRED"
    assert candidates[0]["heuristic"] == "public-symbol-name-not-found-in-test-ast; may have indirect coverage"
    assert report["safety"]["candidates_executable"] is False


def test_analyzer_suppresses_agent_version_history_when_named_in_paired_test(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "core" / "agent_versioning.py").write_text(
        """
class AgentVersionRegistry:
    def history(self, agent_name):
        return ()
""",
        encoding="utf-8",
    )
    (root / "tests" / "test_agent_versioning.py").write_text(
        """
import core.agent_versioning as versioning

def test_history_is_returned_unchanged():
    assert versioning.AgentVersionRegistry.history(None, "developer") == ()
""",
        encoding="utf-8",
    )
    report = analyze(root, catalog, queue, state, runtime)
    assert all(item["source_function"] != "AgentVersionRegistry.history" for item in report["candidates"])


def test_analyzer_discovers_unmentioned_symbols_across_the_shared_allowlist(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "core" / "control_tower.py").write_text(
        "class ControlTowerDecision:\n"
        "    def approved_task_matches(self, task):\n"
        "        return task is not None\n"
        "\n"
        "def task_hash(task_id):\n"
        "    return str(task_id)\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_control_tower.py").write_text(
        "def test_control_tower_exists():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    catalog = _write(tmp_path / "catalog.json", {"tasks": []})
    queue = _write(tmp_path / "queue.json", {"tasks": []})
    state = _write(
        tmp_path / "state.json",
        {"completed": [], "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None}},
    )
    runtime = root / "core" / "line_development_runtime.py"
    runtime.write_text("_DETERMINISTIC_AUTONOMOUS_TASK_TARGETS = {}\n", encoding="utf-8")

    report = analyze(root, catalog, queue, state, runtime)
    assert report["candidate_count"] == 2
    assert {item["source_function"] for item in report["candidates"]} == {
        "ControlTowerDecision.approved_task_matches",
        "task_hash",
    }
    assert all(item["target_test"] == "tests/test_control_tower.py" for item in report["candidates"])
    assert report["safety"]["candidates_executable"] is False


def test_analyzer_does_not_follow_symlinked_source_or_test_targets(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    external = tmp_path / "outside.py"
    external.write_text("def should_not_be_scanned():\n    return True\n", encoding="utf-8")
    source = root / "core" / "agent_runtime.py"
    source.unlink()
    source.symlink_to(external)

    report = analyze(root, catalog, queue, state, runtime)

    assert report["candidate_count"] == 0
    assert report["candidates"] == []


def test_public_function_discovery_skips_protocol_and_abstract_stubs():
    source = '''
from abc import abstractmethod
from typing import Protocol

class VoicePipeline(Protocol):
    def handle(self, request):
        ...

class Base:
    @abstractmethod
    def execute(self):
        raise NotImplementedError

class Concrete:
    def handle(self, request):
        return request
'''
    assert _public_functions(source) == [("Concrete.handle", 15)]


def test_comments_and_docstrings_do_not_hide_uncovered_symbols(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "tests" / "test_agent_runtime.py").write_text(
        '''
# uncovered_boundary is mentioned here but never called.

def test_documentation_only():
    """The uncovered_boundary helper will be covered in a future test."""
    assert True
''',
        encoding="utf-8",
    )
    report = analyze(root, catalog, queue, state, runtime)
    assert report["candidate_count"] == 1
    assert report["candidates"][0]["source_function"] == "uncovered_boundary"


def test_imported_alias_reference_counts_as_symbol_use(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "tests" / "test_agent_runtime.py").write_text(
        '''
from core.agent_runtime import uncovered_boundary as boundary_check

def test_boundary_check():
    assert boundary_check("value") == "value"
''',
        encoding="utf-8",
    )
    report = analyze(root, catalog, queue, state, runtime)
    assert report["candidate_count"] == 0
    assert report["status"] == "NO_SAFE_CANDIDATE"


def test_string_literal_does_not_count_as_symbol_reference(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "tests" / "test_agent_runtime.py").write_text(
        '''
def test_name_is_only_data():
    assert "uncovered_boundary" in "uncovered_boundary"
''',
        encoding="utf-8",
    )
    report = analyze(root, catalog, queue, state, runtime)
    assert report["candidate_count"] == 1


def test_invalid_test_python_blocks_discovery_without_guessing(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "tests" / "test_agent_runtime.py").write_text(
        "def test_broken(:\n    pass\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="test source AST is invalid"):
        analyze(root, catalog, queue, state, runtime)


def test_analyzer_round_robins_targets_before_applying_candidate_cap(tmp_path: Path):
    root = tmp_path / "repo"
    (root / "core").mkdir(parents=True)
    (root / "tests").mkdir()
    first_names = [f"first_target_gap_{index}" for index in range(6)]
    (root / "core" / "agent_events.py").write_text(
        "".join(f"def {name}(value):\n    return value\n\n" for name in first_names),
        encoding="utf-8",
    )
    (root / "tests" / "test_agent_events.py").write_text(
        "def test_existing():\n    assert True\n", encoding="utf-8"
    )
    (root / "core" / "github_integration_status.py").write_text(
        "def later_target_gap(value):\n    return value\n", encoding="utf-8"
    )
    (root / "tests" / "test_github_integration_status.py").write_text(
        "def test_existing():\n    assert True\n", encoding="utf-8"
    )
    catalog = _write(tmp_path / "catalog.json", {"tasks": []})
    queue = _write(tmp_path / "queue.json", {"tasks": []})
    state = _write(
        tmp_path / "state.json",
        {"completed": [], "recovery_ai": {"schema_version": 1, "tasks": {}, "checkpoint": None}},
    )
    runtime = root / "core" / "line_development_runtime.py"
    runtime.write_text("_DETERMINISTIC_AUTONOMOUS_TASK_TARGETS = {}\n", encoding="utf-8")

    report = analyze(root, catalog, queue, state, runtime)

    assert report["candidate_count"] == 4
    assert any(
        item["target_test"] == "tests/test_github_integration_status.py"
        for item in report["candidates"]
    )
    assert sum(
        item["target_test"] == "tests/test_agent_events.py"
        for item in report["candidates"]
    ) == 3
    assert all(item["status"] == "REVIEW_REQUIRED" for item in report["candidates"])
    assert report["discovery_diagnostics"]["candidate_pool_count_before_global_cap"] == 7
    assert report["discovery_diagnostics"]["global_candidate_cap_reached"] is True
    assert report["safety"]["candidates_executable"] is False


def test_main_reports_blocked_on_invalid_catalog_without_writing_output(tmp_path: Path, monkeypatch, capsys):
    import sys

    from scripts import catalog_exhaustion_analyzer

    invalid_catalog = tmp_path / "catalog.json"
    invalid_catalog.write_text("{invalid json", encoding="utf-8")
    output = tmp_path / "report.json"
    output.write_text("preserve-existing-output\n", encoding="utf-8")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "catalog_exhaustion_analyzer",
            "--catalog", str(invalid_catalog),
            "--queue", str(tmp_path / "queue.json"),
            "--state", str(tmp_path / "state.json"),
            "--runtime", str(tmp_path / "runtime.py"),
            "--output", str(output),
        ],
    )

    assert catalog_exhaustion_analyzer.main() == 2
    assert capsys.readouterr().out.strip() == "CATALOG_EXHAUSTION_ANALYZER_BLOCKED: ValueError"
    assert output.read_text(encoding="utf-8") == "preserve-existing-output\n"

def test_main_blocks_invalid_recovery_state_without_creating_report(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import argparse

    from scripts import catalog_exhaustion_analyzer

    root, catalog, queue, state, runtime = _fixture(tmp_path)
    state.write_text(
        json.dumps({
            "completed": [],
            "recovery_ai": {"schema_version": 99, "tasks": {}, "checkpoint": None},
        }),
        encoding="utf-8",
    )
    output = tmp_path / "report.json"
    namespace = argparse.Namespace(
        repo_root=root,
        catalog=catalog,
        queue=queue,
        state=state,
        runtime=runtime,
        existing_issues=None,
        output=output,
    )
    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", lambda _self: namespace)

    assert catalog_exhaustion_analyzer.main() == 2
    assert capsys.readouterr().out.strip() == "CATALOG_EXHAUSTION_ANALYZER_BLOCKED: ValueError"
    assert not output.exists()

def test_main_writes_review_only_candidate_report_on_success(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    import sys

    from scripts import catalog_exhaustion_analyzer

    root, catalog, queue, state, runtime = _fixture(tmp_path)
    output = tmp_path / "report.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "catalog_exhaustion_analyzer",
            "--repo-root", str(root),
            "--catalog", str(catalog),
            "--queue", str(queue),
            "--state", str(state),
            "--runtime", str(runtime),
            "--output", str(output),
        ],
    )

    assert catalog_exhaustion_analyzer.main() == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["status"] == "REVIEW_REQUIRED"
    assert report["candidate_count"] == 1
    assert report["catalog_ids_without_runtime_plan"] == []



def test_analyzer_does_not_propose_cli_main_when_paired_subprocess_test_runs_script(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    source = root / "core" / "agent_runtime.py"
    test = root / "tests" / "test_agent_runtime.py"
    source.write_text(
        'def main():\n'
        '    return 0\n'
        '\n'
        'if __name__ == "__main__":\n'
        '    raise SystemExit(main())\n',
        encoding="utf-8",
    )
    test.write_text(
        'import subprocess\n'
        'from pathlib import Path\n'
        'def test_cli_entrypoint():\n'
        '    script = Path("agent_runtime.py")\n'
        '    subprocess.run(["python", str(script)], check=True)\n',
        encoding="utf-8",
    )

    report = analyze(root, catalog, queue, state, runtime)

    assert report["candidate_count"] == 0
    assert report["status"] == "NO_SAFE_CANDIDATE"
    assert report["discovery_diagnostics"]["referenced_symbol_count"] == 1


def test_monkeypatch_attribute_reference_does_not_count_as_direct_call(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "tests" / "test_agent_runtime.py").write_text(
        '''
import worker

def test_replaces_helper_for_caller(monkeypatch):
    monkeypatch.setattr(worker, "uncovered_boundary", lambda value: value)
    assert True
''',
        encoding="utf-8",
    )

    report = analyze(root, catalog, queue, state, runtime)

    assert report["candidate_count"] == 1
    assert report["candidates"][0]["source_function"] == "uncovered_boundary"
    assert report["safety"]["candidates_executable"] is False



def test_unrelated_same_name_attribute_call_does_not_hide_candidate(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "core" / "agent_runtime.py").write_text(
        "def ask_text(prompt):\n    return prompt\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_agent_runtime.py").write_text(
        """
class Unrelated:
    def ask_text(self, prompt):
        return prompt

def test_unrelated_method_is_not_source_coverage():
    assert Unrelated().ask_text("hello") == "hello"
""",
        encoding="utf-8",
    )

    report = analyze(root, catalog, queue, state, runtime)

    assert report["candidate_count"] == 1
    assert report["candidates"][0]["source_function"] == "ask_text"


def test_attribute_call_on_imported_source_module_counts_as_coverage(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "core" / "agent_runtime.py").write_text(
        "def ask_text(prompt):\n    return prompt\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_agent_runtime.py").write_text(
        """
import core.agent_runtime as worker

def test_source_module_call_is_coverage():
    assert worker.ask_text("hello") == "hello"
""",
        encoding="utf-8",
    )

    report = analyze(root, catalog, queue, state, runtime)

    assert report["candidate_count"] == 0
    assert report["status"] == "NO_SAFE_CANDIDATE"

def test_attribute_call_on_from_imported_source_module_alias_counts_as_coverage(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "core" / "agent_runtime.py").write_text(
        "def ask_text(prompt):" + chr(10) + "    return prompt",
        encoding="utf-8",
    )
    (root / "tests" / "test_agent_runtime.py").write_text(
        """from core import agent_runtime as worker

def test_source_module_call_is_coverage():
    assert worker.ask_text("hello") == "hello"
""",
        encoding="utf-8",
    )
    report = analyze(root, catalog, queue, state, runtime)
    assert report["candidate_count"] == 0
    assert report["status"] == "NO_SAFE_CANDIDATE"

def test_from_package_import_of_source_module_alias_counts_as_coverage(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "core" / "agent_runtime.py").write_text(
        "def uncovered_boundary(value):\n    return value\n", encoding="utf-8"
    )
    (root / "tests" / "test_agent_runtime.py").write_text(
        "from core import agent_runtime as worker\n"
        "def test_call():\n    assert worker.uncovered_boundary('value') == 'value'\n",
        encoding="utf-8",
    )
    report = analyze(root, catalog, queue, state, runtime)
    assert report["candidate_count"] == 0
    assert report["status"] == "NO_SAFE_CANDIDATE"
    assert report["discovery_diagnostics"]["referenced_symbol_count"] == 1


def test_from_package_import_of_sibling_module_does_not_hide_candidate(tmp_path: Path):
    root, catalog, queue, state, runtime = _fixture(tmp_path)
    (root / "tests" / "test_agent_runtime.py").write_text(
        "from core import unrelated_module as worker\n"
        "def test_call():\n    assert worker.uncovered_boundary('value') == 'value'\n",
        encoding="utf-8",
    )
    report = analyze(root, catalog, queue, state, runtime)
    assert report["candidate_count"] == 1
    assert report["candidates"][0]["source_function"] == "uncovered_boundary"

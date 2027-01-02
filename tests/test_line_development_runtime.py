import json
from core import line_development_runtime as runtime
from core.multi_agent import AgentResult, AgentRole, AgentTask
from scripts import line_development_worker_v2 as worker


def test_no_publish_trial_requires_all_three_guards(monkeypatch, capsys):
    monkeypatch.setenv("AUTONOMOUS_NO_PUBLISH_TRIAL", "true")
    monkeypatch.setenv("AUTO_DEPLOY", "false")
    monkeypatch.setenv("AUTO_APPLY_PATCH", "false")
    monkeypatch.setenv("dispatch_allowed", "true")
    assert runtime._run_no_publish_trial("a" * 40, ["tests/test_sample.py"]) == 1
    assert "dispatch_allowed_guard_missing" in capsys.readouterr().out


def test_no_publish_trial_verifies_head_and_never_stages_or_commits(monkeypatch, capsys):
    from types import SimpleNamespace
    monkeypatch.setenv("AUTONOMOUS_NO_PUBLISH_TRIAL", "true")
    monkeypatch.setenv("AUTO_DEPLOY", "false")
    monkeypatch.setenv("AUTO_APPLY_PATCH", "false")
    monkeypatch.setenv("dispatch_allowed", "false")
    calls = []
    ok = lambda stdout="": SimpleNamespace(returncode=0, stdout=stdout, stderr="")
    responses = [ok("a" * 40 + chr(10)), ok(), ok(" M tests/test_sample.py" + chr(10)), ok("tests/test_sample.py" + chr(10)), ok(), ok(), ok("diff --git a/tests/test_sample.py b/tests/test_sample.py" + chr(10))]
    def fake_run(command, **kwargs):
        calls.append(command)
        return responses.pop(0)
    monkeypatch.setattr(runtime.worker, "run", fake_run)
    assert runtime._run_no_publish_trial("a" * 40, ["tests/test_sample.py"]) == 0
    assert [command[1] for command in calls] == ["rev-parse", "diff", "status", "diff", "diff", "ls-files", "diff"]
    assert not any(command[1] in {"add", "commit", "push"} for command in calls)
    assert "NO_PUBLISH_TRIAL=PASS" in capsys.readouterr().out


def test_no_publish_trial_blocks_untracked_or_out_of_scope_files(monkeypatch, capsys):
    from types import SimpleNamespace
    for key, value in {"AUTONOMOUS_NO_PUBLISH_TRIAL":"true","AUTO_DEPLOY":"false","AUTO_APPLY_PATCH":"false","dispatch_allowed":"false"}.items():
        monkeypatch.setenv(key, value)
    ok = lambda stdout="": SimpleNamespace(returncode=0, stdout=stdout, stderr="")
    responses = [ok("a" * 40 + chr(10)), ok(), ok(" M tests/test_sample.py" + chr(10)), ok("tests/test_sample.py" + chr(10)), ok(), ok("tmp/unexpected.txt" + chr(10))]
    monkeypatch.setattr(runtime.worker, "run", lambda *args, **kwargs: responses.pop(0))
    assert runtime._run_no_publish_trial("a" * 40, ["tests/test_sample.py"]) == 1
    assert "unexpected_changed_paths" in capsys.readouterr().out


def test_explicit_comment_plan_is_deterministic(tmp_path, monkeypatch):
    target = tmp_path / "line_development.py"
    target.write_text("_WORKFLOW_FILE = \".github/workflows/line-development.yml\"\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan = runtime._explicit_comment_plan(
        'line_development.py に「LINE自動開発E2E」というコメントを1行追加して、pytestを実行してください',
        'line_development.py',
    )
    assert plan is not None
    assert plan["no_change"] is False
    assert plan["source"] == "deterministic_self_test"
    change = plan["changes"][0]
    assert change["file"] == "line_development.py"
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    assert change["new"].endswith("# LINE自動開発E2E\n")
    assert worker.validate_plan(plan, "line_development.py") == (
        True,
        "line_development.py",
    )


def test_explicit_comment_plan_is_idempotent(tmp_path, monkeypatch):
    target = tmp_path / "line_development.py"
    target.write_text("_WORKFLOW_FILE = \".github/workflows/line-development.yml\"\n# LINE自動開発E2E\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan = runtime._explicit_comment_plan(
        'line_development.py に「LINE自動開発E2E」というコメントを1行追加して',
        "line_development.py",
    )

    assert plan == {"no_change": True, "source": "deterministic_self_test"}


def test_validate_plan_rejects_oversized_change():
    plan = {
        "no_change": False,
        "changes": [
            {
                "file": "tests/test_line_development.py",
                "old": "x" * 1201,
                "new": "y",
            }
        ],
    }

    assert worker.validate_plan(plan, "tests/test_line_development.py") == (
        False,
        "change_too_large",
    )



def test_review_coverage_gap_task_with_deterministic_plan_is_provider_free(monkeypatch):
    task_id = "review-coverage-gap-703fa3c06b"
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    assert runtime._is_review_coverage_gap_task_id(task_id)
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    assert runtime._is_review_coverage_gap_task_id(task_id)
    assert task_id in runtime._DETERMINISTIC_AUTONOMOUS_TASK_TARGETS
    assert runtime._is_provider_free_autonomous_task(task_id)
    assert runtime._is_provider_free_autonomous_task("uhip-confidence-out-of-range-rejection")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "manual")
    assert not runtime._is_review_coverage_gap_task_id(task_id)


def test_obsidian_review_gap_has_bounded_deterministic_plan(monkeypatch, tmp_path):
    chosen = "tests/test_obsidian.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    original = (worker.ROOT / chosen).read_text(encoding="utf-8")
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(
        chosen, "review-coverage-gap-4d4b38db3b"
    )

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    if plan.get("no_change") is True:
        assert "test_search_notes_skips_unreadable_notes" in original
        assert worker.validate_plan(plan, chosen) == (True, "no_change")
    else:
        change = plan["changes"][0]
        assert change["file"] == chosen
        assert len(change["old"]) <= 1200
        assert len(change["new"]) <= 1800
        candidate = original.replace(change["old"], change["new"], 1)
        compile(candidate, chosen, "exec")
        assert "test_search_notes_skips_unreadable_notes" in candidate
        assert worker.validate_plan(plan, chosen) == (True, chosen)
    assert runtime._is_provider_free_autonomous_task("review-coverage-gap-4d4b38db3b")


def test_obsidian_invalid_utf8_boundary_task_has_deterministic_append_plan(monkeypatch, tmp_path):
    chosen = "tests/test_obsidian.py"
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    original = (worker.ROOT / chosen).read_text(encoding="utf-8")
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    assert runtime._DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[task_id] == chosen
    assert runtime._is_provider_free_autonomous_task(task_id)
    plan, error = runtime._deterministic_autonomous_test_plan(chosen, task_id)

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    if plan.get("no_change") is True:
        assert "def test_search_notes_skips_invalid_utf8_boundary(" in original
        assert worker.validate_plan(plan, chosen) == (True, "no_change")
        return
    assert plan["no_change"] is False
    assert len(plan["changes"]) == 1
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert change["old"] == original.splitlines(keepends=True)[-1]
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_search_notes_skips_invalid_utf8_boundary" in candidate
    assert 'write_bytes(b"\\xff")' in candidate
    assert 'write_text("needle", encoding="utf-8")' in candidate
    assert worker.validate_plan(plan, chosen) == (True, chosen)


def test_obsidian_invalid_utf8_boundary_task_plan_is_idempotent_and_target_bound(monkeypatch, tmp_path):
    chosen = "tests/test_obsidian.py"
    task_id = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (worker.ROOT / chosen).read_text(encoding="utf-8")
    target.write_text(
        source + '\n\ndef test_search_notes_skips_invalid_utf8_boundary(tmp_path: Path) -> None:\n    pass\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(chosen, task_id)
    assert error is None
    assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}

    wrong_target, wrong_error = runtime._deterministic_autonomous_test_plan(
        "tests/test_stocks.py", task_id
    )
    assert wrong_target is None
    assert wrong_error == "deterministic_target_mismatch"


def test_obsidian_review_gap_plan_is_idempotent_and_target_bound(monkeypatch, tmp_path):
    chosen = "tests/test_obsidian.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (worker.ROOT / chosen).read_text(encoding="utf-8")
    target.write_text(source + "\n\ndef test_search_notes_skips_unreadable_notes():\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(
        chosen, "review-coverage-gap-4d4b38db3b"
    )
    assert error is None
    assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}

    wrong_target, wrong_error = runtime._deterministic_autonomous_test_plan(
        "tests/test_stocks.py", "review-coverage-gap-4d4b38db3b"
    )
    assert wrong_target is None
    assert wrong_error == "deterministic_target_mismatch"


def test_review_coverage_gap_task_requires_exact_single_test_path(monkeypatch):
    task_id = "review-coverage-gap-4f1b715515"
    chosen = "tests/test_stocks.py"
    instruction = (
        "人手レビュー後に限り、tests/test_stocks.py に safe_stock_quote の境界条件を検証する"
        "新しい回帰テストを1件追加してください。変更は指定テストファイル1つだけ。"
    )
    state = runtime.DevelopmentState(
        client=object(),
        instruction=instruction,
        autonomous_task_id=task_id,
        chosen=chosen,
    )
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_stocks.py"]')

    assert runtime._is_review_coverage_gap_task(state, task_id)
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    assert runtime._is_review_coverage_gap_task(state, task_id)
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_stocks.py", "core/stocks.py"]')
    assert not runtime._is_review_coverage_gap_task(state, task_id)

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_voice_contract.py"]')
    assert not runtime._is_review_coverage_gap_task(state, task_id)

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_stocks.py"]')
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "manual")
    assert not runtime._is_review_coverage_gap_task(state, task_id)


def test_catalog_review_coverage_gap_task_uses_append_only_gate_without_prompt_phrases(monkeypatch):
    task_id = "review-coverage-gap-ebd1f95c95"
    chosen = "tests/test_line_development_worker_v2.py"
    state = runtime.DevelopmentState(
        client=object(),
        instruction="既存の回帰テスト不足を補う",
        autonomous_task_id=task_id,
        chosen=chosen,
    )
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_line_development_worker_v2.py"]')

    assert runtime._is_review_coverage_gap_task(state, task_id)

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_line_development_worker_v2.py", "core/example.py"]')
    assert not runtime._is_review_coverage_gap_task(state, task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_other.py"]')
    assert not runtime._is_review_coverage_gap_task(state, task_id)
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_line_development_worker_v2.py"]')
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "manual")
    assert not runtime._is_review_coverage_gap_task(state, task_id)


def test_catalog_review_coverage_gap_implementer_uses_append_only_plan(monkeypatch):
    task_id = "review-coverage-gap-ebd1f95c95"
    chosen = "tests/test_line_development_worker_v2.py"
    state = runtime.DevelopmentState(
        client=object(),
        instruction="既存の回帰テスト不足を補う",
        autonomous_task_id=task_id,
        chosen=chosen,
    )
    plan = {
        "no_change": False,
        "source": "append_only_review_task",
        "changes": [{
            "file": chosen,
            "old": "def test_existing():\\n    pass\\n",
            "new": "def test_existing():\\n    pass\\n\\ndef test_new():\\n    assert True\\n",
        }],
    }
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_line_development_worker_v2.py"]')
    monkeypatch.setattr(worker, "context_for", lambda path: "current test file")
    monkeypatch.setattr(worker, "build_append_only_test_plan", lambda *args: (plan, ""))
    monkeypatch.setattr(worker, "validate_plan", lambda *args: (True, chosen))
    monkeypatch.setattr(worker, "apply_plan", lambda value: (True, "applied", [chosen]))

    def forbidden_generic_plan(*args, **kwargs):
        raise AssertionError("catalog review-gap task must not use generic plan generation")

    monkeypatch.setattr(worker, "build_plan", forbidden_generic_plan)
    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask("implementer", AgentRole.IMPLEMENTER, "Implement one reviewed regression test.")
    )

    assert result.success is True
    assert result.summary == "guarded append-only regression test applied"
    assert result.changed_resources == frozenset({chosen})


def test_review_coverage_gap_no_change_is_unresolved_without_coverage_evidence(monkeypatch):
    task_id = "review-coverage-gap-ebd1f95c95"
    chosen = "tests/test_line_development_worker_v2.py"
    state = runtime.DevelopmentState(
        client=object(),
        instruction="既存の回帰テスト不足を補う",
        autonomous_task_id=task_id,
        chosen=chosen,
    )
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_line_development_worker_v2.py"]')
    monkeypatch.setattr(worker, "context_for", lambda path: "current test file")
    monkeypatch.setattr(
        worker,
        "build_append_only_test_plan",
        lambda *args: ({"no_change": True, "source": "append_only_review_task"}, ""),
    )

    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask("implementer", AgentRole.IMPLEMENTER, "Implement one reviewed regression test.")
    )

    assert result.success is False
    assert result.summary == (
        "model_unresolved: NO_CHANGE lacks independent coverage evidence"
    )
    assert state.touched == []


def test_review_coverage_gap_implementer_uses_append_only_plan(monkeypatch):
    task_id = "review-coverage-gap-4f1b715515"
    chosen = "tests/test_stocks.py"
    instruction = (
        "人手レビュー後に限り、tests/test_stocks.py に safe_stock_quote の境界条件を検証する"
        "新しい回帰テストを1件追加してください。変更は指定テストファイル1つだけ。"
    )
    state = runtime.DevelopmentState(
        client=object(),
        instruction=instruction,
        autonomous_task_id=task_id,
        chosen=chosen,
    )
    plan = {
        "no_change": False,
        "source": "append_only_review_task",
        "changes": [{
            "file": chosen,
            "old": "def test_existing():\n    pass\n",
            "new": "def test_existing():\n    pass\n\ndef test_new():\n    assert True\n",
        }],
    }
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_stocks.py"]')
    monkeypatch.setattr(worker, "context_for", lambda path: "current test file")
    monkeypatch.setattr(worker, "build_append_only_test_plan", lambda *args: (plan, ""))
    monkeypatch.setattr(worker, "validate_plan", lambda *args: (True, chosen))
    monkeypatch.setattr(worker, "apply_plan", lambda value: (True, "applied", [chosen]))

    def forbidden_generic_plan(*args, **kwargs):
        raise AssertionError("review-gap tasks must not use generic search/replace generation")

    monkeypatch.setattr(worker, "build_plan", forbidden_generic_plan)

    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask("implementer", AgentRole.IMPLEMENTER, "Implement one reviewed regression test.")
    )

    assert result.success is True
    assert result.summary == "guarded append-only regression test applied"
    assert result.changed_resources == frozenset({chosen})



def test_fallback_safe_target_fails_closed_instead_of_guessing():
    files = [
        "tests/test_management_router.py",
        "core/management_router.py",
    ]

    assert runtime._fallback_safe_target(files) is None


def test_fallback_safe_target_returns_none_when_only_tests_are_available():
    assert runtime._fallback_safe_target([
        "tests/test_management_router.py",
        "uhip/tests/test_schema_contracts.py",
    ]) is None


def test_deterministic_manager_uses_declared_target_without_llm(monkeypatch):
    task_id = "uhip-confidence-out-of-range-rejection"
    chosen = "uhip/tests/test_schema_contracts.py"
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setattr(runtime.worker, "repo_files", lambda: [chosen])

    def forbidden_model_selection(*args, **kwargs):
        raise AssertionError("deterministic task must not call model-backed file selection")

    monkeypatch.setattr(runtime.worker, "choose_file", forbidden_model_selection)
    state = runtime.DevelopmentState(
        client=None,
        instruction="Add the confidence out-of-range schema contract test.",
        autonomous_task_id=task_id,
    )

    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask(
            "manager",
            AgentRole.MANAGER,
            "Select one safe implementation target.",
            resources=frozenset({"target-selection"}),
        )
    )

    assert result.success is True
    assert result.summary == f"selected {chosen}"
    assert state.chosen == chosen


def test_test_only_task_uses_exact_allowlisted_target_without_llm(monkeypatch):
    task_id = "render-client-service-readiness-deadline-timeout-20261231"
    chosen = "tests/test_render_client.py"
    allowed = json.dumps([chosen])
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", task_id)
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", allowed)
    monkeypatch.setattr(runtime.worker, "repo_files", lambda: [chosen])

    def forbidden_model_selection(*args, **kwargs):
        raise AssertionError("exact test-only task must not call model-backed target selection")

    monkeypatch.setattr(runtime.worker, "choose_file", forbidden_model_selection)
    state = runtime.DevelopmentState(
        client=None,
        instruction="Add the exact approved Render readiness timeout regression test.",
        autonomous_task_id=task_id,
    )
    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask(
            "manager",
            AgentRole.MANAGER,
            "Select one safe implementation target.",
            resources=frozenset({"target-selection"}),
        )
    )

    assert result.success is True
    assert result.summary == f"selected {chosen}"
    assert state.chosen == chosen
    assert runtime._is_provider_free_autonomous_task(task_id) is True
    assert runtime._uses_isolated_test_admission(task_id, chosen, allowed) is True
    assert runtime._uses_isolated_test_admission(task_id, "tests/test_stocks.py", allowed) is False
    assert runtime._is_provider_free_autonomous_task("unlisted-test-only-task") is False


def test_self_improvement_observation_records_locally_without_external_ai(monkeypatch, tmp_path):
    monkeypatch.setenv("SELF_IMPROVEMENT_HISTORY_PATH", str(tmp_path / "history.jsonl"))
    monkeypatch.setenv("SELF_IMPROVEMENT_CREATOR_CRITIC", "true")
    calls = []

    def fake_cycle(report, history_path, *, target_paths, control_tower):
        calls.append((report, history_path, target_paths, control_tower))
        return type("Result", (), {
            "new_signals": (),
            "analysis": type("Analysis", (), {"recurring_patterns": ()})(),
            "proposals": (),
            "approved_proposals": (),
        })()

    def forbidden_provider_initialization(*args, **kwargs):
        raise AssertionError("local-only observation must not initialize external providers")

    monkeypatch.setattr(runtime, "build_creator_critic_loop", forbidden_provider_initialization)
    monkeypatch.setattr(runtime, "run_self_improvement_cycle", fake_cycle)
    monkeypatch.setattr(runtime, "ControlTower", lambda **kwargs: kwargs)

    result = runtime.observe_self_improvement(
        object(),
        "uhip/tests/test_schema_contracts.py",
        allow_external_ai=False,
    )

    assert result is not None
    assert len(calls) == 1
    assert calls[0][1] == tmp_path / "history.jsonl"
    assert calls[0][2] == ("uhip/tests/test_schema_contracts.py",)
    assert calls[0][3]["creator_critic"] is None


def test_deterministic_task_id_does_not_disable_unrelated_self_improvement_calls(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "uhip-confidence-out-of-range-rejection")
    monkeypatch.setenv("SELF_IMPROVEMENT_CREATOR_CRITIC", "false")
    monkeypatch.setenv("SELF_IMPROVEMENT_HISTORY_PATH", str(tmp_path / "history.jsonl"))

    def fake_cycle(report, history_path, *, target_paths, control_tower):
        return type("Result", (), {
            "new_signals": (),
            "analysis": type("Analysis", (), {"recurring_patterns": ()})(),
            "proposals": (),
            "approved_proposals": (),
        })()

    monkeypatch.setattr(runtime, "ControlTower", lambda **kwargs: object())
    monkeypatch.setattr(runtime, "run_self_improvement_cycle", fake_cycle)

    result = runtime.observe_self_improvement(object(), "tests/test_agent_runtime.py")

    assert result is not None


def test_debugger_restores_before_building_real_worker_plan(monkeypatch):
    state = runtime.DevelopmentState(client=object(), instruction="fix the failing implementation")
    state.chosen = "core/example.py"
    state.touched = ["core/example.py"]
    events = []

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def restore(paths):
        events.append(("restore", tuple(paths)))
        state_restored[0] = True

    state_restored = [False]

    def context_for(path):
        assert state_restored[0], "context_for must run after restore"
        events.append(("context", path))
        return "clean baseline context"

    def build_plan(client, instruction, chosen, context, test_output):
        assert state_restored[0], "build_plan must run after restore"
        assert context == "clean baseline context"
        events.append(("build_plan", test_output))
        return {
            "no_change": False,
            "changes": [{"file": chosen, "old": "clean", "new": "fixed"}],
        }

    def validate_plan_with_bounded_repairs(client, instruction, chosen, plan, context):
        events.append(("validate", chosen))
        return plan, True, chosen

    def apply_plan(plan):
        events.append(("apply", plan["changes"][0]["file"]))
        return True, "ok", [plan["changes"][0]["file"]]

    monkeypatch.setattr(worker, "restore", restore)
    monkeypatch.setattr(worker, "context_for", context_for)
    monkeypatch.setattr(worker, "build_plan", build_plan)
    monkeypatch.setattr(worker, "apply_plan", apply_plan)

    executor = runtime.DevelopmentExecutor(state)
    result = executor.execute(
        AgentTask(
            "debug:1:tester",
            AgentRole.DEBUGGER,
            "Analyze and fix the test failure: anchor mismatch",
            frozenset({"working-tree"}),
        )
    )

    assert result.success
    assert [name for name, _ in events] == ["restore", "context", "build_plan", "apply"]
    assert state.touched == ["core/example.py"]


def test_implementer_routes_plan_validation_through_bounded_repair(monkeypatch):
    chosen = "core/structured_output.py"
    rejected = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "old", "new": "x" * 2000}],
    }
    repaired = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "def target():\n    old\n", "new": "def target():\n    new\n"}],
    }
    calls = []

    monkeypatch.setattr(
        runtime.worker,
        "build_plan",
        lambda *args, **kwargs: rejected,
    )

    def repair(*args, **kwargs):
        calls.append("repair")
        return repaired

    monkeypatch.setattr(runtime.worker, "repair_size_plan", repair)
    monkeypatch.setattr(
        runtime.worker,
        "apply_plan",
        lambda plan: (True, "applied", [chosen]),
    )

    state = runtime.DevelopmentState(
        client=object(),
        instruction="tests/test_management_router.py を最小修正",
        chosen=chosen,
    )
    executor = runtime.DevelopmentExecutor(state)
    task = AgentTask(
        "implementer",
        AgentRole.IMPLEMENTER,
        "Implement the requested test change.",
        resources=frozenset({"working-tree"}),
    )

    result = executor.execute(task)

    assert result.success
    assert result.summary == "guarded change applied"
    assert calls == ["repair"]
    assert state.plan == repaired
    assert state.touched == [chosen]


def test_implementer_routes_apply_failure_through_bounded_anchor_repair(monkeypatch):
    chosen = "core/structured_output.py"
    plan = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "missing", "new": "replacement"}],
    }
    repaired = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "exact", "new": "replacement"}],
    }
    calls = []

    monkeypatch.setattr(
        runtime.worker,
        "build_plan",
        lambda *args, **kwargs: plan,
    )

    def apply_with_repair(client, instruction, selected, current_plan, context):
        calls.append(("apply", selected, current_plan))
        return repaired, True, "applied", [selected]

    monkeypatch.setattr(runtime.worker, "apply_plan_with_bounded_anchor_repair", apply_with_repair)

    state = runtime.DevelopmentState(
        client=object(),
        instruction="tests/test_management_router.py を最小修正",
        chosen=chosen,
    )
    executor = runtime.DevelopmentExecutor(state)
    task = AgentTask(
        "implementer",
        AgentRole.IMPLEMENTER,
        "Implement the requested test change.",
        resources=frozenset({"working-tree"}),
    )

    result = executor.execute(task)

    assert result.success
    assert calls and calls[0][0] == "apply"
    assert state.plan == repaired
    assert state.touched == [chosen]




def test_deterministic_autonomous_test_plan_hand_sign_within_size_bounds(monkeypatch, tmp_path):
    target = tmp_path / "uhip" / "tests" / "test_schema_contracts.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    real_file = runtime.worker.ROOT / "uhip" / "tests" / "test_schema_contracts.py"
    target.write_text(real_file.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-test")

    plan, err = runtime._deterministic_autonomous_test_plan("uhip/tests/test_schema_contracts.py", "hand-sign-uhip-contract-test")

    assert err is None
    assert plan is not None
    assert plan["no_change"] is False
    assert plan["source"] == "deterministic_autonomous_task"
    assert len(plan["changes"]) == 1
    change = plan["changes"][0]
    assert change["file"] == "uhip/tests/test_schema_contracts.py"
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    # Must pass worker.validate_plan cleanly without size/marker repairs
    ok, detail = runtime.worker.validate_plan(plan, "uhip/tests/test_schema_contracts.py")
    assert ok is True
    assert detail == "uhip/tests/test_schema_contracts.py"


def test_negative_confidence_plan_rejects_decorated_anchor(monkeypatch, tmp_path):
    chosen = "uhip/tests/test_schema_contracts.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "from pytest import mark\n\n@mark.xfail\n"
        "def test_adapter_schema_rejects_unknown_risk():\n"
        "    pass\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-negative-confidence")

    plan, err = runtime._deterministic_autonomous_test_plan(chosen, "hand-sign-uhip-contract-negative-confidence")

    assert plan is None
    assert err == "deterministic_plan_invalid:anchor_not_standalone_def"


def test_negative_confidence_plan_rejects_commented_anchor(monkeypatch, tmp_path):
    chosen = "uhip/tests/test_schema_contracts.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "# preserve this test\n\n"
        "def test_adapter_schema_rejects_unknown_risk():\n"
        "    pass\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-negative-confidence")

    plan, err = runtime._deterministic_autonomous_test_plan(chosen, "hand-sign-uhip-contract-negative-confidence")

    assert plan is None
    assert err == "deterministic_plan_invalid:anchor_not_standalone_def"


def test_negative_confidence_plan_preserves_existing_test_body_and_is_syntax_safe(monkeypatch, tmp_path):
    chosen = "uhip/tests/test_schema_contracts.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    show = runtime.worker.run(["git", "show", f"HEAD:{chosen}"])
    assert show.returncode == 0
    original = show.stdout
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-negative-confidence")

    plan, err = runtime._deterministic_autonomous_test_plan(chosen, "hand-sign-uhip-contract-negative-confidence")

    assert err is None
    assert plan is not None
    change = plan["changes"][0]
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert candidate.count("def test_universal_event_accepts_zero_confidence_hand_event():") == 1
    assert candidate.count("def test_adapter_schema_rejects_unknown_risk():") == 1
    assert "    adapter = {" in candidate
    assert "    with pytest.raises(jsonschema.ValidationError):" in candidate
    assert candidate.index(
        "def test_universal_event_accepts_zero_confidence_hand_event():"
    ) < candidate.index("def test_adapter_schema_rejects_unknown_risk():")


def test_queue_progress_empty_queue_plan_is_deterministic(monkeypatch, tmp_path):
    target = "tests/test_distributed_loop_queue_progress.py"
    path = tmp_path / target
    path.parent.mkdir(parents=True)
    path.write_text(
        chr(10).join([
            "from pathlib import Path",
            "import json",
            "from scripts.distributed_loop_queue_progress import calculate_progress",
            "",
            "def test_progress_uses_runtime_queue_and_counts_refill_tasks(tmp_path: Path):",
            "    pass",
            "",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    plan, err = runtime._deterministic_autonomous_test_plan(
        target, "distributed-loop-queue-progress-empty-queue-regression-v2"
    )
    assert err is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert "test_empty_runtime_queue_reports_zero_progress_for_not_run_v2" in plan["changes"][0]["new"]


def test_deterministic_autonomous_test_plan_no_change_when_test_present(monkeypatch, tmp_path):
    target = tmp_path / "uhip" / "tests" / "test_schema_contracts.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("def test_universal_event_accepts_hand_event_with_recognition_failure(): pass\n", encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-test")

    plan, err = runtime._deterministic_autonomous_test_plan("uhip/tests/test_schema_contracts.py", "hand-sign-uhip-contract-test")

    assert err is None
    assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}


def test_deterministic_autonomous_test_plan_fails_closed_on_anchor_mismatch(monkeypatch, tmp_path):
    target = tmp_path / "uhip" / "tests" / "test_schema_contracts.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("# anchor missing completely\n", encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-test")

    plan, err = runtime._deterministic_autonomous_test_plan("uhip/tests/test_schema_contracts.py", "hand-sign-uhip-contract-test")

    assert plan is None
    assert "anchor_count" in err


def test_implementer_applies_deterministic_task_plan_without_llm_repair(monkeypatch, tmp_path):
    chosen = "uhip/tests/test_schema_contracts.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    real_file = runtime.worker.ROOT / chosen
    target.write_text(real_file.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-test")

    state = runtime.DevelopmentState(
        client=object(),
        instruction="ハンドサイン契約テストを追加して",
        chosen=chosen,
    )
    executor = runtime.DevelopmentExecutor(state)
    task = AgentTask(
        "implementer",
        AgentRole.IMPLEMENTER,
        "Implement the hand-sign test.",
        resources=frozenset({"working-tree"}),
    )

    result = executor.execute(task)

    assert result.success is True
    assert result.summary == "guarded change applied"
    assert state.touched == [chosen]
    updated_text = target.read_text(encoding="utf-8")
    assert "def test_universal_event_accepts_hand_event_with_recognition_failure():" in updated_text


def test_debugger_rejects_llm_mutation_for_deterministic_task(monkeypatch):
    chosen = "uhip/tests/test_schema_contracts.py"
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "hand-sign-uhip-contract-test")

    state = runtime.DevelopmentState(
        client=object(),
        instruction="ハンドサイン契約テストを追加して",
        chosen=chosen,
    )
    executor = runtime.DevelopmentExecutor(state)
    task = AgentTask(
        "debugger",
        AgentRole.DEBUGGER,
        "Retry the failed test.",
        resources=frozenset({"working-tree"}),
    )

    result = executor.execute(task)

    assert result.success is False
    assert "must not be mutated by LLM" in result.summary


def test_phase_start_deterministic_task_plan_is_syntax_safe(monkeypatch, tmp_path):
    chosen = "uhip/tests/test_schema_contracts.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    original = (
        "def test_existing_event():\n"
        "    event = {}\n"
        "    validate(event, EVENT_SCHEMA)\n\n\n"
        "def test_universal_event_rejects_application_specific_command():\n"
        "    pass\n"
    )
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen,
        "hand-sign-uhip-contract-phase-start",
    )

    assert err is None
    assert plan is not None
    assert plan["no_change"] is False
    assert plan["source"] == "deterministic_autonomous_task"
    change = plan["changes"][0]
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert candidate.count("def test_universal_event_accepts_hand_event_with_phase_start():") == 1
    assert '"phase": "start"' in candidate


def test_new_distributed_queue_tasks_have_deterministic_plans(monkeypatch, tmp_path):
    cases = [
        (
            "hand-sign-uhip-contract-left-hand",
            "uhip/tests/test_schema_contracts.py",
            "def test_universal_event_rejects_application_specific_command():\n    pass\n",
            '"label": "left"',
            '"mirrored": False',
        ),
        (
            "router-regression-jobs-market-metadata",
            "tests/test_management_router.py",
            "def test_preserves_multi_specialist_candidates_and_priority() -> None:\n    pass\n",
            'decision = route(ManagementRequest("u", "JobsとNYダウの情報を一緒に教えて"))',
            '["market", "jobs"]',
        ),
        (
            "router-regression-english-casefold",
            "tests/test_management_router.py",
            "def test_preserves_multi_specialist_candidates_and_priority() -> None:\n    pass\n",
            'eNgLiShで会話したい',
            "Specialist.ENGLISH",
        ),
        (
            "uhip-confidence-out-of-range-rejection",
            "uhip/tests/test_schema_contracts.py",
            "def test_universal_event_rejects_application_specific_command():\n    pass\n",
            '"calibrated": 1.01',
            "confidence-range-session-20261009",
        ),
        (
            "router-regression-stock-jobs-priority",
            "tests/test_management_router.py",
            "def test_preserves_market_priority_over_jobs_for_mixed_request() -> None:\n    pass\n",
            "test_router_regression_stock_jobs_priority_distributed_loop",
            '["stocks", "jobs"]',
        ),
        (
            "router-regression-market-channel-metadata",
            "tests/test_management_router.py",
            "def test_normalizes_full_width_input_and_preserves_channel_metadata() -> None:\n    pass\n",
            "test_router_regression_market_channel_metadata_distributed_loop",
            "distributed-loop-regression",
        ),
        (
            "macos-readiness-audit-no-secret-leak",
            "tests/test_macos_kanban_obsidian_readiness.py",
            "def test_load_env_file_ignores_comments_and_strips_quotes(tmp_path: Path):\n    pass\n",
            "secret-canary-never-logged",
            'report["project_writes"] == 0',
        ),
    ]

    for task_id, chosen, original, expected_one, expected_two in cases:
        target = tmp_path / chosen
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(original, encoding="utf-8")
        monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

        plan, err = runtime._deterministic_autonomous_test_plan(chosen, task_id)

        assert err is None
        assert plan is not None
        assert plan["no_change"] is False
        change = plan["changes"][0]
        candidate = original.replace(change["old"], change["new"], 1)
        compile(candidate, chosen, "exec")
        assert expected_one in candidate
        assert expected_two in candidate


def test_confidence_rejection_plan_is_idempotent_when_test_exists(monkeypatch, tmp_path):
    chosen = "uhip/tests/test_schema_contracts.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "def test_universal_event_rejects_out_of_range_calibrated_confidence():\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen,
        "uhip-confidence-out-of-range-rejection",
    )

    assert err is None
    assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}


def test_repairer_fails_closed_for_deterministic_task_without_llm(monkeypatch):
    chosen = "uhip/tests/test_schema_contracts.py"
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "uhip-confidence-out-of-range-rejection")

    state = runtime.DevelopmentState(
        client=object(),
        instruction="Add the confidence out-of-range schema test.",
        chosen=chosen,
    )
    executor = runtime.DevelopmentExecutor(state)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("LLM plan generation must not run for deterministic tasks")

    monkeypatch.setattr(runtime.worker, "build_plan", fail_if_called)
    task = AgentTask(
        "repairer",
        AgentRole.REPAIRER,
        "Retry the failed deterministic test.",
        resources=frozenset({"working-tree"}),
    )

    result = executor.execute(task)

    assert result.success is False
    assert result.summary == "deterministic test failure; no LLM repair"


def test_router_regression_plans_are_idempotent_when_tests_exist(monkeypatch, tmp_path):
    chosen = "tests/test_management_router.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "def test_router_regression_stock_jobs_priority_distributed_loop():\n    pass\n\n"
        "def test_router_regression_market_channel_metadata_distributed_loop():\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    for task_id in (
        "router-regression-stock-jobs-priority",
        "router-regression-market-channel-metadata",
    ):
        plan, err = runtime._deterministic_autonomous_test_plan(chosen, task_id)
        assert err is None
        assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}

def test_refactorer_receives_current_repair_task_context(monkeypatch):
    chosen = "core/example.py"
    task_context = "Reviewer failure: stale assertion remains in test_example"
    state = runtime.DevelopmentState(
        client=object(),
        instruction="Fix the example implementation",
    )
    state.chosen = chosen
    state.touched = [chosen]
    state.test_output = "Old test output unrelated to reviewer failure"
    calls = {}

    def build_plan(client, instruction, path, context, test_output):
        calls["instruction"] = instruction
        calls["test_output"] = test_output
        return {
            "no_change": False,
            "changes": [{"file": path, "old": "before", "new": "after"}],
        }

    monkeypatch.setattr(worker, "build_plan", build_plan)
    monkeypatch.setattr(worker, "context_for", lambda path: "current source context")
    monkeypatch.setattr(
        worker,
        "validate_plan_with_bounded_repairs",
        lambda client, instruction, path, plan, context: (plan, True, "validated"),
    )
    monkeypatch.setattr(
        worker,
        "apply_plan_with_bounded_anchor_repair",
        lambda client, instruction, path, plan, context: (
            plan,
            True,
            "applied",
            [path],
        ),
    )

    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask(
            "refactor:reviewer-failure",
            AgentRole.REFACTORER,
            task_context,
            frozenset({"working-tree"}),
        )
    )

    assert result.success
    assert task_context in calls["instruction"]
    assert "Fix the example implementation" in calls["instruction"]
    assert task_context in calls["test_output"]
    assert "Old test output unrelated to reviewer failure" in calls["test_output"]



def test_ai_speaker_empty_transcript_plan_handles_existing_unannotated_test(monkeypatch, tmp_path):
    chosen = "tests/test_ai_speaker.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    original = (
        "class FakeBrain:\n"
        "    def __init__(self): self.requests = []\n"
        "def test_ai_speaker_rejects_empty_transcript():\n"
        "    brain = FakeBrain()\n"
        "    try:\n"
        '        raise ValueError("speech transcript must not be empty")\n'
        "    except ValueError as exc:\n"
        '        assert str(exc) == "speech transcript must not be empty"\n'
        "    else:\n"
        '        raise AssertionError("empty transcript must fail closed")\n'
    )
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen, "ai-speaker-empty-transcript-no-brain-call"
    )

    assert err is None
    assert plan is not None
    assert plan["no_change"] is False
    change = plan["changes"][0]
    assert change["old"] == '        raise AssertionError("empty transcript must fail closed")\n'
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert candidate.count("def test_ai_speaker_rejects_empty_transcript()") == 1
    assert "    assert brain.requests == []\n" in candidate


def test_ai_speaker_empty_transcript_plan_is_idempotent_after_assertion(monkeypatch, tmp_path):
    chosen = "tests/test_ai_speaker.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "def test_ai_speaker_rejects_empty_transcript():\n"
        "    brain = FakeBrain()\n"
        '    assert brain.requests == []\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen, "ai-speaker-empty-transcript-no-brain-call"
    )

    assert err is None
    assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}


def test_refill_malformed_completed_state_plan_is_syntax_safe_and_bounded(monkeypatch, tmp_path):
    chosen = "tests/test_autonomous_task_refill.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    anchor = "def test_refill_fails_closed_when_recovery_ai_state_is_missing(tmp_path: Path):\n    pass\n"
    target.write_text(anchor, encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen, "refill-rejects-malformed-completed-state"
    )

    assert err is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert plan["no_change"] is False
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = anchor.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_refill_fails_closed_on_non_string_completed_state" in candidate
    assert "completed state must be a string list" in candidate
    assert worker.validate_plan(plan, chosen) == (True, chosen)


def test_self_improvement_history_plan_is_syntax_safe_and_bounded(monkeypatch, tmp_path):
    chosen = "tests/test_self_improvement_state.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    anchor = "def test_sanitizer_discards_raw_error_text_and_unknown_fields():\n    pass\n"
    target.write_text(anchor, encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen, "self-improvement-history-malformed-jsonl-regression"
    )

    assert err is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert plan["no_change"] is False
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = anchor.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_read_jsonl_skips_malformed_rows_and_preserves_valid_order" in candidate
    assert "\\n" in candidate
    assert worker.validate_plan(plan, chosen) == (True, chosen)




def test_three_new_refill_seed_plans_are_syntax_safe_and_bounded(tmp_path, monkeypatch):
    chosen = "tests/test_autonomous_task_refill.py"
    cases = [
        (
            "refill-rejects-nonobject-recovery-task-map",
            "def test_refill_fails_closed_on_invalid_recovery_ai_schema(tmp_path: Path):",
            "test_refill_fails_closed_on_nonobject_recovery_task_map",
        ),
        (
            "refill-rejects-boolean-catalog-addition-cap",
            "def test_refill_rejects_duplicate_catalog_ids(tmp_path: Path):",
            "test_refill_rejects_boolean_catalog_addition_cap",
        ),
        (
            "refill-rejects-non-ascii-task-id",
            "def test_refill_rejects_duplicate_existing_queue_ids(tmp_path: Path):",
            "test_refill_rejects_non_ascii_task_id",
        ),
        (
            "refill-preserves-catalog-order-within-addition-cap",
            "def test_refill_reports_catalog_exhaustion_by_durable_state(tmp_path: Path):",
            "test_refill_preserves_catalog_order_within_addition_cap",
        ),
    ]
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    for task_id, anchor, expected_name in cases:
        original = anchor + "\n    pass\n"
        target.write_text(original, encoding="utf-8")
        plan, err = runtime._deterministic_autonomous_test_plan(chosen, task_id)

        assert err is None, task_id
        assert plan is not None, task_id
        assert plan["no_change"] is False, task_id
        change = plan["changes"][0]
        assert change["file"] == chosen
        assert len(change["old"]) <= 1200
        assert len(change["new"]) <= 1800
        candidate = original.replace(change["old"], change["new"], 1)
        compile(candidate, chosen, "exec")
        assert expected_name in candidate
        assert worker.validate_plan(plan, chosen) == (True, chosen)


def test_duplicate_approved_task_builds_one_bounded_deterministic_change(monkeypatch, tmp_path):
    chosen = "tests/test_autonomous_task_proposals.py"
    anchor = "def test_approved_tasks_respect_remaining_queue_capacity(tmp_path):\n"
    original = anchor + "    pass\n"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(
        chosen, "proposal-generator-deduplicates-approved-task-ids-20261027"
    )

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert plan["no_change"] is False
    assert len(plan["changes"]) == 1
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_duplicate_approved_issues_with_same_registered_task_id_are_queued_once" in candidate
    assert worker.validate_plan(plan, chosen) == (True, chosen)


def test_four_reviewed_refill_tasks_have_deterministic_bounded_plans(tmp_path, monkeypatch):
    cases = [
        (
            "distributed-loop-dispatch-duplicate-active-run-guard-regression",
            "tests/test_distributed_loop_trigger.py",
            "def test_dispatch_acknowledges_only_after_run_is_visible(monkeypatch):",
            "test_dispatch_does_not_post_when_run_is_already_active_distributed_loop",
        ),
        (
            "proposal-generator-resume-review-exclusion-regression",
            "tests/test_autonomous_task_proposals.py",
            "def test_approved_tasks_respect_remaining_queue_capacity(tmp_path):",
            "test_approved_registered_task_is_not_queued_when_resume_requires_review",
        ),
        (
            "queue-progress-ignores-unrelated-pass-results-regression",
            "tests/test_distributed_loop_queue_progress.py",
            "def test_progress_rejects_duplicate_queue_ids(tmp_path: Path):",
            "test_progress_ignores_pass_and_no_change_results_outside_runtime_queue",
        ),
        (
            "proposal-generator-conflicting-catalog-definitions-regression",
            "tests/test_autonomous_task_proposals.py",
            "def test_fails_closed_on_missing_recovery_state(tmp_path):",
            "test_conflicting_duplicate_catalog_definitions_fail_closed",
        ),
    ]
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    for task_id, chosen, anchor_line, expected_name in cases:
        target = tmp_path / chosen
        target.parent.mkdir(parents=True, exist_ok=True)
        anchor = anchor_line + "\n"
        original = anchor + "    pass\n"
        target.write_text(original, encoding="utf-8")

        plan, err = runtime._deterministic_autonomous_test_plan(chosen, task_id)

        assert err is None, task_id
        assert plan is not None, task_id
        assert plan["no_change"] is False, task_id
        change = plan["changes"][0]
        assert change["file"] == chosen
        assert change["old"] == anchor
        assert len(change["old"]) <= 1200
        assert len(change["new"]) <= 1800
        candidate = original.replace(change["old"], change["new"], 1)
        compile(candidate, chosen, "exec")
        assert expected_name in candidate
        assert worker.validate_plan(plan, chosen) == (True, chosen)
        if task_id == "queue-progress-ignores-unrelated-pass-results-regression":
            assert r'+ "\n" +' in change["new"]
            assert r'+ "\n", encoding="utf-8")' in change["new"]


def test_refill_regression_task_builds_one_bounded_deterministic_change(monkeypatch, tmp_path):
    chosen = "tests/test_autonomous_task_refill.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        chr(10).join([
            "def test_refill_reports_catalog_exhaustion_by_durable_state(tmp_path: Path):",
            "    pass",
            "",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen, "loop-refill-empty-catalog-next-safe-test-20261023"
    )

    assert err is None
    assert plan is not None
    assert plan["no_change"] is False
    assert plan["source"] == "deterministic_autonomous_task"
    assert len(plan["changes"]) == 1
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    compile(target.read_text(encoding="utf-8").replace(change["old"], change["new"], 1), chosen, "exec")


def test_priority_boundary_task_uses_deterministic_registered_target(monkeypatch, tmp_path):
    chosen = "tests/test_control_tower_decision.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "def test_priority_rejects_bool_float_and_out_of_range_values():\\n    pass\\n\\n"
        "def test_priority_accepts_integer_boundaries():\\n    pass\\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    assert runtime._DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[
        "control-tower-decision-priority-type-boundaries"
    ] == chosen
    plan, error = runtime._deterministic_autonomous_test_plan(
        chosen, "control-tower-decision-priority-type-boundaries"
    )

    assert error is None
    assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}


def test_priority_boundary_task_fails_closed_when_regression_tests_missing(monkeypatch, tmp_path):
    chosen = "tests/test_control_tower_decision.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("def test_existing_case():\\n    pass\\n", encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(
        chosen, "control-tower-decision-priority-type-boundaries"
    )

    assert plan is None
    assert error == "required_regression_test_missing:priority_boundaries"

def test_safe_continuation_depth_four_task_has_deterministic_bounded_plan(tmp_path, monkeypatch):
    chosen = "tests/test_continuous_distributed_loop_workflow.py"
    anchor = "def test_continuation_depth_missing_fails_closed(tmp_path):\n"
    original = anchor + "    pass\n\n"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(
        chosen, "safe-continuation-depth-four-regression-20261026"
    )

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert plan["no_change"] is False
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_safe_continuation_depth_guard_accepts_depth_four" in candidate
    assert worker.validate_plan(plan, chosen) == (True, chosen)



def test_development_repair_planner_preserves_task_contract():
    state = runtime.DevelopmentState(
        client=object(),
        instruction="Fix the failing development task",
    )
    planner = runtime.DevelopmentRepairPlanner(state)
    failed_task = AgentTask(
        "implementation:sample",
        AgentRole.IMPLEMENTER,
        "Implement the requested change",
        resources=frozenset({"working-tree", "tests"}),
    )
    result = AgentResult(
        failed_task.task_id,
        False,
        "AssertionError: expected value",
    )

    repair = planner.repair_task(failed_task, result, 2)

    assert repair.task_id == "repair:2:implementation:sample"
    assert repair.role is AgentRole.REPAIRER
    assert repair.resources == failed_task.resources
    assert "Use the normal guarded repair planner." in repair.instruction
    assert "AssertionError: expected value" in repair.instruction


def test_development_repair_planner_uses_deterministic_retry_for_comment_task():
    state = runtime.DevelopmentState(
        client=None,
        instruction="line_development.py にコメントを1行追加する",
        chosen="line_development.py",
    )
    planner = runtime.DevelopmentRepairPlanner(state)
    failed_task = AgentTask(
        "comment:self-test",
        AgentRole.TESTER,
        "Run the deterministic self-test",
        resources=frozenset({"working-tree"}),
    )
    result = AgentResult(failed_task.task_id, False, "test failed")

    repair = planner.repair_task(failed_task, result, 1)

    assert "Use deterministic retry; do not call an LLM or parse JSON." in repair.instruction
    assert "Use the normal guarded repair planner." not in repair.instruction


def test_development_repair_planner_bounds_failure_summary():
    state = runtime.DevelopmentState(
        client=object(),
        instruction="Fix the failing development task",
    )
    planner = runtime.DevelopmentRepairPlanner(state)
    failed_task = AgentTask(
        "implementation:large-error",
        AgentRole.IMPLEMENTER,
        "Implement the requested change",
    )
    long_summary = "x" * 1600

    repair = planner.repair_task(
        failed_task,
        AgentResult(failed_task.task_id, False, long_summary),
        3,
    )

    assert len(repair.instruction) <= len(
        "Use the normal guarded repair planner. Repair after IMPLEMENTER failure: "
    ) + 1500
    assert repair.instruction.endswith("x" * 1500)


def test_refactorer_skips_only_bounded_malformed_plan_failures(monkeypatch):
    chosen = "core/example.py"
    state = runtime.DevelopmentState(
        client=object(),
        instruction="Fix the example implementation",
    )
    state.chosen = chosen
    state.touched = [chosen]
    state.test_output = "The focused tests passed"

    monkeypatch.setattr(
        worker,
        "build_plan",
        lambda *args, **kwargs: {"no_change": False, "changes": []},
    )
    monkeypatch.setattr(worker, "context_for", lambda path: "current source context")
    monkeypatch.setattr(
        worker,
        "validate_plan_with_bounded_repairs",
        lambda *args, **kwargs: (
            {"no_change": False, "changes": []},
            False,
            "invalid_change_count_repair_failed",
        ),
    )
    monkeypatch.setattr(
        worker,
        "apply_plan_with_bounded_anchor_repair",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("rejected refactor plan must never be applied")
        ),
    )

    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask(
            "refactor:bounded-plan-failure",
            AgentRole.REFACTORER,
            "Optional cleanup after the implementation fix",
            frozenset({"working-tree"}),
        )
    )

    assert result.success is True
    assert result.summary == (
        "refactor skipped after bounded plan repair: invalid_change_count_repair_failed"
    )
    assert result.changed_resources == frozenset()


def test_refactorer_keeps_protected_file_violations_fail_closed(monkeypatch):
    chosen = "core/example.py"
    state = runtime.DevelopmentState(
        client=object(),
        instruction="Fix the example implementation",
    )
    state.chosen = chosen
    state.touched = [chosen]

    monkeypatch.setattr(
        worker,
        "build_plan",
        lambda *args, **kwargs: {"no_change": False, "changes": []},
    )
    monkeypatch.setattr(worker, "context_for", lambda path: "current source context")
    monkeypatch.setattr(
        worker,
        "validate_plan_with_bounded_repairs",
        lambda *args, **kwargs: (
            {"no_change": False, "changes": []},
            False,
            "protected_file:.github/workflows/deploy.yml",
        ),
    )

    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask(
            "refactor:protected-file",
            AgentRole.REFACTORER,
            "Optional cleanup after the implementation fix",
            frozenset({"working-tree"}),
        )
    )

    assert result.success is False
    assert result.summary == (
        "refactor plan rejected: protected_file:.github/workflows/deploy.yml"
    )


def test_project_registry_list_projects_task_plan_is_deterministic(monkeypatch, tmp_path):
    chosen = "tests/test_project_registry.py"
    anchor = (
        '    assert serialized["supported_agents"] == ["implementer", "tester"]\n'
        '    assert isinstance(serialized["supported_agents"], list)\n'
    )
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "from core.project_registry import DEFAULT_PROJECT, ProjectRecord, ProjectRegistry\n\n"
        "def test_existing():\n"
        "    pass\n\n"
        "def test_project_record_to_dict_serializes_supported_agents_as_list():\n"
        "    serialized = {\"supported_agents\": [\"implementer\", \"tester\"]}\n"
        + anchor,
        encoding="utf-8",
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen, "review-coverage-gap-703fa3c06b"
    )

    assert err is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert change["old"] == anchor
    assert "def test_list_projects_returns_ordered_snapshot_without_exposing_registry()" in change["new"]
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800


def test_catalog_exhaustion_dedup_task_plan_is_deterministic(monkeypatch, tmp_path):
    chosen = "tests/test_catalog_exhaustion_candidate_adapter.py"
    anchor = "def test_distributed_workflow_wires_analyzer_adapter_before_review_pool(tmp_path):\n"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(anchor + "    pass\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, err = runtime._deterministic_autonomous_test_plan(
        chosen,
        "catalog-exhaustion-adapter-deduplicates-duplicate-findings-20261031",
    )

    assert err is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert change["old"] == anchor
    assert "def test_duplicate_catalog_candidates_are_deduplicated_within_report()" in change["new"]
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800



def test_operational_validation_plan_adds_only_a_new_e2e_test(monkeypatch, tmp_path):
    chosen = "tests/test_line_development.py"
    anchor = "def test_shared_read_only_guard_blocks_app_style_constraints_too():\n"
    original = (
        "from line_development import extract_development_instruction\n\n"
        "def test_existing_case():\n"
        "    assert True\n\n"
        + anchor
        + "    pass\n"
    )
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_operational_validation_plan(
        "LINE AI Secretaryの自動開発基盤を実運用テストしてください。",
        chosen,
    )

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_operational_validation"
    assert len(plan["changes"]) == 1
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert change["old"] == anchor
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert runtime.worker._test_definitions_unchanged(chosen, change["old"], change["new"])
    assert "test_operational_validation_phrase_is_classified_as_development_command" in candidate
    assert runtime.worker.validate_plan(plan, chosen) == (True, chosen)


def test_operational_validation_plan_is_idempotent(monkeypatch, tmp_path):
    chosen = "tests/test_line_development.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "def test_operational_validation_phrase_is_classified_as_development_command():\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_operational_validation_plan(
        "実運用検証してください。",
        chosen,
    )

    assert error is None
    assert plan == {"no_change": True, "source": "deterministic_operational_validation"}



def test_new_refill_cli_tasks_use_bounded_deterministic_plans(monkeypatch, tmp_path):
    cases = [
        (
            "task-refill-cli-test-20261102",
            "test_refill_main_cli_adds_one_approved_task",
            'report["added_ids"] == ["task-cli-new"]',
        ),
        (
            "task-refill-read-json-test-20261102",
            "test_read_json_rejects_non_object_root",
            "JSON root must be an object",
        ),
    ]
    chosen = "tests/test_autonomous_task_refill.py"
    anchor = '    assert queue.read_text(encoding="utf-8") == queue_before'
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    for task_id, expected_name, expected_marker in cases:
        original = "def existing_test():\n" + anchor + "\n"
        target.write_text(original, encoding="utf-8")
        plan, error = runtime._deterministic_autonomous_test_plan(chosen, task_id)

        assert error is None, task_id
        assert plan is not None, task_id
        assert plan["source"] == "deterministic_autonomous_task"
        assert plan["no_change"] is False
        assert runtime._DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[task_id] == chosen
        assert len(plan["changes"]) == 1
        change = plan["changes"][0]
        assert change["old"] == anchor
        assert change["file"] == chosen
        assert len(change["old"]) <= 1200
        assert len(change["new"]) <= 1800
        candidate = original.replace(change["old"], change["new"], 1)
        compile(candidate, chosen, "exec")
        assert expected_name in candidate
        assert expected_marker in candidate
        assert runtime.worker.validate_plan(plan, chosen) == (True, chosen)


def test_unknown_goal_status_task_plan_is_bounded_and_test_only(monkeypatch, tmp_path):
    task_id = "proposal-generator-unknown-goal-status-exclusion-regression-20261125"
    chosen = "tests/test_autonomous_task_proposals.py"
    anchor = '@pytest.mark.parametrize("goal", [\n'
    target_file = tmp_path / chosen
    target_file.parent.mkdir(parents=True, exist_ok=True)
    original = anchor + "    [],\n])\ndef test_existing(goal):\n    pass\n"
    target_file.write_text(original, encoding="utf-8")
    monkeypatch.setattr(runtime.worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(chosen, task_id)

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert plan["no_change"] is False
    assert runtime._DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[task_id] == chosen
    assert len(plan["changes"]) == 1
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert change["old"] == anchor
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_unknown_goal_autopilot_status_still_excludes_task" in candidate
    assert runtime.worker.validate_plan(plan, chosen) == (True, chosen)


def test_provider_block_reason_allows_only_runner_local_lfm3_for_distributed_loop(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    assert runtime._provider_block_reason("review-coverage-gap-4f1b715515") is None

    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://example.com:11434")
    assert runtime._provider_block_reason("review-coverage-gap-4f1b715515") == "distributed_loop_ollama_configuration_not_allowed"
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "unapproved-model")
    assert runtime._provider_block_reason("review-coverage-gap-4f1b715515") == "distributed_loop_ollama_configuration_not_allowed"


def test_provider_block_reason_rejects_model_task_without_free_provider(monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "manual")
    monkeypatch.delenv("RSI_MODEL_PROVIDER", raising=False)
    monkeypatch.delenv("RSI_OPENROUTER_MODEL", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert runtime._provider_block_reason("") == "free_openrouter_provider_not_configured"


def test_provider_block_reason_accepts_only_configured_free_openrouter(monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "manual")
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "openrouter")
    monkeypatch.setenv("RSI_OPENROUTER_MODEL", "openrouter/free")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    assert runtime._provider_block_reason("") is None
    monkeypatch.setenv("RSI_OPENROUTER_MODEL", "paid/model")
    assert runtime._provider_block_reason("") == "free_openrouter_provider_not_configured"


def test_provider_block_reason_allows_only_declared_provider_free_task(monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    task_id = "uhip-confidence-out-of-range-rejection"
    assert runtime._provider_block_reason(task_id) is None
    assert runtime._provider_block_reason("review-coverage-gap-703fa3c06b") is None



def test_execute_reports_local_model_unavailable_as_blocked_without_provider(monkeypatch):
    captured = {}
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "minimal-mvp-loop")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "review-coverage-gap-812f52f5b3")

    class _AllowedStopController:
        def __init__(self, shared_status_checker=None):
            self.shared_status_checker = shared_status_checker

        def assert_can_execute(self):
            return None

    monkeypatch.setattr(runtime, "ImmediateStopController", _AllowedStopController)
    monkeypatch.setattr(
        runtime,
        "_write_development_audit_to_google_sheets",
        lambda **kwargs: captured.update(kwargs),
    )

    assert runtime.execute("Run the bounded review coverage task") == 83
    assert captured["status"] == "BLOCKED"
    assert captured["exit_detail"] == "free_openrouter_provider_not_configured"



def test_provider_block_reason_allows_groq_only_for_mac_local(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "groq")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("RSI_GROQ_MODEL", "openai/gpt-oss-20b")
    monkeypatch.setenv("RSI_GROQ_FREE_TIER_CONFIRMED", "true")
    assert runtime._provider_block_reason("") is None

    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "github-actions")
    assert runtime._provider_block_reason("") == "free_openrouter_provider_not_configured"


def test_provider_block_reason_holds_mac_groq_without_free_tier_confirmation(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "groq")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.delenv("RSI_GROQ_FREE_TIER_CONFIRMED", raising=False)
    assert runtime._provider_block_reason("") == "groq_free_tier_not_confirmed"


def test_provider_block_reason_holds_mac_groq_without_key(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "groq")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_GROQ_FREE_TIER_CONFIRMED", "true")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert runtime._provider_block_reason("") == "groq_configuration_missing"



def test_mac_local_review_rejects_invalid_commit_sha_before_git(monkeypatch):
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")

    def forbidden_run(*args, **kwargs):
        raise AssertionError("git diff must not run for invalid SHAs")

    monkeypatch.setattr(runtime.worker, "run", forbidden_run)
    import pytest

    with pytest.raises(RuntimeError, match="mac_local_review_invalid_commit_sha"):
        runtime._run_mac_local_independent_review("HEAD", "a" * 40)


def test_mac_local_review_rejects_report_path_outside_tmp(monkeypatch):
    from types import SimpleNamespace
    import pytest

    class FakeCompletions:
        def create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="VERDICT: PASS\nNo material findings."))]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4:12b")
    monkeypatch.setenv("MAC_LOCAL_REVIEW_REPORT_PATH", "/etc/mac-local-review.txt")
    monkeypatch.setattr(
        runtime.worker,
        "run",
        lambda command: SimpleNamespace(returncode=0, stdout="diff --git a/a b/a"),
    )
    monkeypatch.setattr(
        "core.local_model_client.create_local_model_client_from_env",
        lambda: fake_client,
    )

    with pytest.raises(RuntimeError, match="mac_local_review_report_path_outside_tmp"):
        runtime._run_mac_local_independent_review("a" * 40, "b" * 40)



def test_mac_local_review_prompt_requires_evidence_backed_findings(monkeypatch):
    from pathlib import Path
    from types import SimpleNamespace

    captured = {}
    report_path = Path("/tmp") / f"mac-local-review-prompt-{id(captured)}.txt"

    class FakeCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="VERDICT: PASS\nNo material findings."))]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4:12b")
    monkeypatch.setenv("MAC_LOCAL_REVIEW_REPORT_PATH", str(report_path))
    monkeypatch.setattr(
        runtime.worker,
        "run",
        lambda command: SimpleNamespace(returncode=0, stdout="diff --git a/a.py b/a.py\n+value = 1"),
    )
    monkeypatch.setattr(
        "core.local_model_client.create_local_model_client_from_env",
        lambda: fake_client,
    )

    try:
        assert runtime._run_mac_local_independent_review("a" * 40, "b" * 40) == "PASS"
        prompt = captured["messages"][1]["content"]
        assert "exact changed file and diff line range" in prompt
        assert "quote the relevant code" in prompt
        assert "concrete failure scenario and its impact" in prompt
        assert "never invent locations or evidence" in prompt
        assert "Check whether existing code" in prompt
        assert "Do not suppress a concrete material issue to obtain PASS" in prompt
    finally:
        report_path.unlink(missing_ok=True)

def test_mac_local_review_holds_when_response_is_truncated(monkeypatch, tmp_path):
    from types import SimpleNamespace
    import pytest

    class FakeCompletions:
        def create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    finish_reason="length",
                    message=SimpleNamespace(content="VERDICT: PASS\nPartial review"),
                )]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4:12b")
    monkeypatch.setenv("MAC_LOCAL_REVIEW_REPORT_PATH", str(tmp_path / "review.txt"))
    monkeypatch.setattr(
        runtime.worker,
        "run",
        lambda command: SimpleNamespace(returncode=0, stdout="diff --git a/a.py b/a.py\n+value = 1"),
    )
    monkeypatch.setattr(
        "core.local_model_client.create_local_model_client_from_env",
        lambda: fake_client,
    )

    with pytest.raises(RuntimeError, match="mac_local_independent_review_incomplete"):
        runtime._run_mac_local_independent_review("a" * 40, "b" * 40)


def test_mac_local_review_holds_on_empty_or_verdict_only_response(monkeypatch, tmp_path):
    from types import SimpleNamespace
    import pytest

    class FakeCompletions:
        def __init__(self, content):
            self.content = content

        def create(self, **kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content=self.content),
                )]
            )

    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4:12b")
    monkeypatch.setenv("MAC_LOCAL_REVIEW_REPORT_PATH", str(tmp_path / "review.txt"))
    monkeypatch.setattr(
        runtime.worker,
        "run",
        lambda command: SimpleNamespace(returncode=0, stdout="diff --git a/a.py b/a.py\n+value = 1"),
    )
    monkeypatch.setattr(
        "core.local_model_client.create_local_model_client_from_env",
        lambda: SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions("VERDICT: PASS"))),
    )

    with pytest.raises(RuntimeError, match="mac_local_independent_review_hold"):
        runtime._run_mac_local_independent_review("a" * 40, "b" * 40)



def test_provider_block_reason_allows_only_local_lfm3_with_separate_gemma_review(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4:12b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    assert runtime._provider_block_reason("") is None

    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "unapproved-model")
    assert runtime._provider_block_reason("") == "mac_local_ollama_configuration_not_allowed"

    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "github-actions")
    assert runtime._provider_block_reason("") == "free_openrouter_provider_not_configured"



def test_observation_error_reports_bounded_validation_detail(monkeypatch, capsys):
    def fail_cycle(*args, **kwargs):
        raise ValueError("memory field exceeds bounded length")

    monkeypatch.setattr(runtime, "run_self_improvement_cycle", fail_cycle)
    monkeypatch.setattr(runtime, "ControlTower", lambda **kwargs: object())

    assert runtime.observe_self_improvement(object(), "tests/example.py") is None
    output = capsys.readouterr().out
    assert "error_class=ValueError" in output
    assert "error_detail=memory field exceeds bounded length" in output
    assert len(output) < 300


def test_policy_admitted_review_gap_task_uses_append_only_gate(monkeypatch):
    task_id = "review-coverage-gap-14d64a3a45"
    chosen = "tests/test_line_development_worker_v2.py"
    instruction = (
        "自律ポリシー test-only-append-v1 による限定テストタスクです。"
        f"{chosen} の末尾に、has_python_compile_failure (scripts/line_development_worker_v2.py:1190) "
        "の境界条件を検証する新しいpytest test関数を1つだけ追記してください。"
        "作業前に既存テスト・fixture・間接カバレッジを確認してください。既存テストが同一の入力・条件・期待結果を検証し、該当するテスト名を具体的に示せる場合に限りNO_CHANGEを報告してください。不確実な場合はNO_CHANGEにせず、重複しない別の境界条件を選んで新しいテストを作成してください。"
        "既存の関数・assert・fixture・parametrize・classは変更、削除、改名、移動禁止。"
        "変更可能なのは指定テストファイル1つだけで、実装コード・workflow・catalog・stateは禁止。"
        "ネットワーク、シークレット、外部プロセス、マージ、デプロイは禁止。"
        "テストは決定的かつローカルで完結させ、ファイル操作が必要ならpytestのtmp_path内に限定してください。"
    )
    state = runtime.DevelopmentState(
        client=object(), instruction=instruction, autonomous_task_id=task_id, chosen=chosen,
    )
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_line_development_worker_v2.py"]')

    assert runtime._is_policy_admitted_append_only_review_gap_task(state)
    assert runtime._is_review_coverage_gap_task(state, task_id)

    # Any missing policy boundary, wrong target, or expanded path scope rejects it.
    unsafe = runtime.DevelopmentState(
        client=object(), instruction=instruction.replace("実装コード・workflow・catalog・stateは禁止。", ""),
        autonomous_task_id=task_id, chosen=chosen,
    )
    assert not runtime._is_review_coverage_gap_task(unsafe, task_id)
    wrong_target = runtime.DevelopmentState(
        client=object(), instruction=instruction, autonomous_task_id=task_id,
        chosen="tests/test_other.py",
    )
    assert not runtime._is_review_coverage_gap_task(wrong_target, task_id)
    monkeypatch.setenv(
        "AUTONOMOUS_ALLOWED_PATHS",
        '["tests/test_line_development_worker_v2.py", "core/line_development_runtime.py"]',
    )
    assert not runtime._is_review_coverage_gap_task(state, task_id)


def test_policy_admitted_review_gap_implementer_uses_append_only_plan(monkeypatch):
    task_id = "review-coverage-gap-14d64a3a45"
    chosen = "tests/test_line_development_worker_v2.py"
    instruction = (
        "自律ポリシー test-only-append-v1 による限定テストタスクです。"
        f"{chosen} の末尾に、has_python_compile_failure の境界条件を検証する"
        "新しいpytest test関数を1つだけ追記してください。"
        "作業前に既存テスト・fixture・間接カバレッジを確認してください。既存テストが同一の入力・条件・期待結果を検証し、該当するテスト名を具体的に示せる場合に限りNO_CHANGEを報告してください。不確実な場合はNO_CHANGEにせず、重複しない別の境界条件を選んで新しいテストを作成してください。"
        "既存の関数・assert・fixture・parametrize・classは変更、削除、改名、移動禁止。"
        "変更可能なのは指定テストファイル1つだけで、実装コード・workflow・catalog・stateは禁止。"
        "ネットワーク、シークレット、外部プロセス、マージ、デプロイは禁止。"
    )
    state = runtime.DevelopmentState(
        client=object(), instruction=instruction, autonomous_task_id=task_id, chosen=chosen,
    )
    plan = {
        "no_change": False, "source": "append_only_review_task",
        "changes": [{"file": chosen, "old": "def test_old():\\n    pass\\n",
                     "new": "def test_old():\\n    pass\\n\\ndef test_new():\\n    assert True\\n"}],
    }
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_line_development_worker_v2.py"]')
    monkeypatch.setattr(worker, "context_for", lambda path: "current test file")
    monkeypatch.setattr(worker, "build_append_only_test_plan", lambda *args: (plan, ""))
    monkeypatch.setattr(worker, "validate_plan", lambda *args: (True, chosen))
    monkeypatch.setattr(worker, "apply_plan", lambda value: (True, "applied", [chosen]))

    def forbidden_generic_plan(*args, **kwargs):
        raise AssertionError("policy-admitted test-only tasks must not use generic JSON plan generation")

    monkeypatch.setattr(worker, "build_plan", forbidden_generic_plan)
    result = runtime.DevelopmentExecutor(state).execute(
        AgentTask("implementer", AgentRole.IMPLEMENTER, "Implement one regression test")
    )
    assert result.success is True
    assert state.plan["source"] == "append_only_review_task"


def test_openclaw_main_review_gap_has_bounded_deterministic_plan(monkeypatch, tmp_path):
    chosen = "tests/test_openclaw_mac_bridge.py"
    task_id = "review-coverage-gap-bfb5b88037"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    original = (
        "def test_run_openclaw_rejects_nonzero_exit_for_non_cleanup_error(monkeypatch, tmp_path):\n"
        "    pass\n"
    )
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(chosen, task_id)

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = original.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_main_rejects_invalid_config_before_opening_http_client" in candidate
    assert worker.validate_plan(plan, chosen) == (True, chosen)
    assert runtime._is_provider_free_autonomous_task(task_id)

    wrong_target, wrong_error = runtime._deterministic_autonomous_test_plan(
        "tests/test_stocks.py", task_id
    )
    assert wrong_target is None
    assert wrong_error == "deterministic_target_mismatch"


def test_openclaw_main_review_gap_plan_is_idempotent(monkeypatch, tmp_path):
    chosen = "tests/test_openclaw_mac_bridge.py"
    task_id = "review-coverage-gap-bfb5b88037"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (
        "def test_run_openclaw_rejects_nonzero_exit_for_non_cleanup_error(monkeypatch, tmp_path):\n"
        "    pass\n\n"
        "def test_main_rejects_invalid_config_before_opening_http_client():\n"
        "    pass\n"
    )
    target.write_text(source, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(chosen, task_id)

    assert error is None
    assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}



def test_provider_block_reason_requires_verified_opencode_local_lane(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "opencode-ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("OPENCODE_LOCAL_INFERENCE_VERIFIED", "false")
    assert runtime._provider_block_reason("review-coverage-gap-4f1b715515") == "opencode_local_inference_not_verified"

    monkeypatch.setenv("OPENCODE_LOCAL_INFERENCE_VERIFIED", "true")
    assert runtime._provider_block_reason("review-coverage-gap-4f1b715515") is None

    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    assert runtime._provider_block_reason("review-coverage-gap-4f1b715515") == "opencode_provider_disallowed_for_mac_local"


def test_provider_block_reason_allows_only_verified_loopback_gemma_litert(monkeypatch):
    monkeypatch.delenv("RSI_MODEL_PROVIDER", raising=False)
    monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "true")
    monkeypatch.setenv("FREE_ONLY_BILLING_GUARD_CONFIRMED", "true")

    assert runtime._provider_block_reason("fresh-recovery-child") is None

    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "https://remote.example/v1")
    assert runtime._provider_block_reason("fresh-recovery-child") == "litert_local_model_configuration_not_allowed"
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "false")
    assert runtime._provider_block_reason("fresh-recovery-child") == "litert_local_model_configuration_not_allowed"


def test_catalog_scoped_deterministic_test_task_uses_isolated_single_file_pytest():
    task_id = "task-refill-read-json-test-20261102"
    target = "tests/test_autonomous_task_refill.py"

    assert runtime._uses_isolated_test_admission(
        task_id, target, '["tests/test_autonomous_task_refill.py"]'
    )
    assert not runtime._uses_isolated_test_admission(
        task_id, target, '["tests/test_other.py"]'
    )
    assert not runtime._uses_isolated_test_admission(
        task_id, "tests/test_other.py", '["tests/test_other.py"]'
    )
    assert not runtime._uses_isolated_test_admission(
        "unregistered-task", target, '["tests/test_autonomous_task_refill.py"]'
    )
    assert not runtime._uses_isolated_test_admission(task_id, target, "not-json")


def test_self_improvement_state_review_gap_plan_uses_unique_suffix_anchor(monkeypatch, tmp_path):
    chosen = "tests/test_self_improvement_state.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True, exist_ok=True)
    source = (worker.ROOT / chosen).read_text(encoding="utf-8")
    target.write_text(source, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = runtime._deterministic_autonomous_test_plan(
        chosen, "review-coverage-gap-d899162953"
    )

    assert error is None
    assert plan is not None
    assert plan["no_change"] is False
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert source.count(change["old"]) == 1
    assert change["old"].endswith("    assert validate_durable_history(rows) == rows\\n")
    candidate = source.replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_atomic_write_jsonl_preserves_original_and_cleans_temp_on_replace_failure" in candidate
    assert worker.validate_plan(plan, chosen) == (True, chosen)

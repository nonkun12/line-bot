import json
import os
import json
import subprocess
import sys

import scripts.line_development_worker_v2 as worker


class _Message:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Message(content)


class _Response:
    def __init__(self, content):
        self.choices = [_Choice(content)]


class FakeCompletions:
    def __init__(self, responses):
        self.responses = list(responses)

    def create(self, **kwargs):
        return _Response(self.responses.pop(0))


class FakeClient:
    def __init__(self, responses):
        self.chat = type("Chat", (), {"completions": FakeCompletions(responses)})()


def test_invalid_change_count_repair_failed_is_reported_as_machine_readable_code(capsys):
    code = worker.emit_machine_readable_failure("Rejected plan: invalid_change_count_repair_failed")
    assert code == "invalid_change_count_repair_failed"
    assert capsys.readouterr().out == "GOAL_WORKER_FAILURE_CODE=invalid_change_count_repair_failed\n"


def test_ask_uses_low_reasoning_effort_by_default(monkeypatch):
    monkeypatch.delenv("DEV_AI_REASONING_EFFORT", raising=False)
    captured = {}

    class CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Response("ok")

    client = type("Client", (), {"chat": type("Chat", (), {"completions": CaptureCompletions()})()})()

    assert worker.ask(client, "system", "prompt") == "ok"
    assert captured["reasoning_effort"] == "low"


def test_append_only_test_generation_uses_reasoning_completion_budget(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    captured = {}

    class CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Response("def test_new_boundary():\n    assert True\n")

    client = type("Client", (), {"chat": type("Chat", (), {"completions": CaptureCompletions()})()})()
    plan, error = worker.build_append_only_test_plan(
        client, "Add one focused boundary regression", "tests/test_sample.py", original
    )

    assert error == ""
    assert plan is not None
    assert captured["max_completion_tokens"] == worker.MAX_APPEND_ONLY_RESPONSE_TOKENS
    assert captured["max_completion_tokens"] <= 700
    assert captured["reasoning_effort"] == "low"
    assert "max_tokens" not in captured
    assert "response_format" not in captured





def test_append_only_test_generation_bounds_context_before_larger_completion(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    captured = {}

    class CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Response("def test_new_boundary():\n    assert True\n")

    client = type("Client", (), {"chat": type("Chat", (), {"completions": CaptureCompletions()})()})()
    oversized_context = "HEAD\n" + ("x" * 9000) + "\nTAIL"
    plan, error = worker.build_append_only_test_plan(
        client, "Add one focused boundary regression", "tests/test_sample.py",
        oversized_context,
    )

    assert error == ""
    assert plan is not None
    prompt = captured["messages"][1]["content"]
    assert len(prompt) < worker.MAX_APPEND_ONLY_CONTEXT_CHARS + 1000
    assert "HEAD" in prompt and "TAIL" in prompt
    assert "append-only context bounded" in prompt
    assert captured["max_completion_tokens"] == worker.MAX_APPEND_ONLY_RESPONSE_TOKENS
    assert captured["max_completion_tokens"] <= 700


def test_append_only_plan_includes_referenced_implementation_function(monkeypatch, tmp_path):
    scripts = tmp_path / "scripts"
    tests = tmp_path / "tests"
    scripts.mkdir()
    tests.mkdir()
    (scripts / "recovery_rag_state.py").write_text(
        "def clean(value):\n"
        "    if not isinstance(value, dict):\n"
        "        raise ValueError('invalid RAG record')\n"
        "    return value\n",
        encoding="utf-8",
    )
    target = tests / "test_recovery_rag_state.py"
    original = "def test_existing():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    captured = {}

    class CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Response("def test_invalid_record_type_is_rejected():\n    assert True\n")

    client = type("Client", (), {"chat": type("Chat", (), {"completions": CaptureCompletions()})()})()
    instruction = (
        "Add a regression for clean (scripts/recovery_rag_state.py:1) "
        "to tests/test_recovery_rag_state.py"
    )
    plan, error = worker.build_append_only_test_plan(
        client, instruction, "tests/test_recovery_rag_state.py", original
    )

    assert error == ""
    assert plan is not None
    prompt = captured["messages"][1]["content"]
    assert "Referenced implementation (read-only context)" in prompt
    assert "Referenced implementation (read-only context):\n" in prompt
    assert "Task:\n" in prompt
    assert "def clean(value):" in prompt
    assert "invalid RAG record" in prompt




def test_append_only_plan_includes_core_referenced_implementation_function(monkeypatch, tmp_path):
    core = tmp_path / "core"
    tests = tmp_path / "tests"
    core.mkdir()
    tests.mkdir()
    (core / "obsidian.py").write_text(
        "class ObsidianVault:\n"
        "    def search_notes(self, keyword):\n"
        "        return keyword\n",
        encoding="utf-8",
    )
    target = tests / "test_obsidian.py"
    original = "def test_existing():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    captured = {}

    class CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Response("def test_invalid_utf8_is_skipped():\n    assert True\n")

    client = type("Client", (), {"chat": type("Chat", (), {"completions": CaptureCompletions()})()})()
    instruction = "Add one regression for search_notes (core/obsidian.py:2)"
    plan, error = worker.build_append_only_test_plan(
        client, instruction, "tests/test_obsidian.py", original
    )

    assert error == ""
    assert plan is not None
    prompt = captured["messages"][1]["content"]
    assert "Referenced implementation (read-only context)" in prompt
    assert "def search_notes(self, keyword):" in prompt


def test_append_only_test_generation_allows_only_tmp_path_child_writes(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    generated = (
        "def test_invalid_utf8_fixture(tmp_path):\n"
        "    (tmp_path / 'invalid.md').write_bytes(bytes([255]))\n"
        "    (tmp_path / 'valid.md').write_text('needle', encoding='utf-8')\n"
        "    assert True\n"
    )

    plan, error = worker.build_append_only_test_plan(
        FakeClient([generated]), "Add one focused boundary regression",
        "tests/test_sample.py", original
    )

    assert error == ""
    assert plan is not None


def test_append_only_test_generation_rejects_tmp_path_escape_writes(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    unsafe_outputs = [
        "def test_escape(tmp_path):\n    (tmp_path.parent / 'outside.md').write_text('x')\n",
        "def test_traversal(tmp_path):\n    (tmp_path / '../outside.md').write_bytes(b'x')\n",
        "def test_rebind(tmp_path):\n    tmp_path = tmp_path.parent\n    (tmp_path / 'outside.md').write_text('x')\n",
        "def test_missing_fixture():\n    (tmp_path / 'outside.md').write_text('x')\n",
    ]

    for generated in unsafe_outputs:
        plan, error = worker.build_append_only_test_plan(
            FakeClient([generated]), "Add one focused boundary regression",
            "tests/test_sample.py", original,
        )
        assert plan is None
        assert error == "append_only_test_unsafe_operation"


def test_referenced_implementation_context_rejects_path_escape(monkeypatch, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (tmp_path / "outside.py").write_text(
        "def clean(value):\n    return value\n", encoding="utf-8"
    )
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    assert worker._referenced_implementation_context(
        "clean (scripts/../outside.py:1)"
    ) == ""


def test_protected_worker_files_are_never_editable():
    assert worker.is_protected("scripts/line_development_worker_v2.py")
    assert worker.is_protected(".github/workflows/line-development.yml")
    assert worker.is_protected("config.py")
    assert not worker.is_protected("app.py")


def test_test_instruction_requires_no_file_target():
    assert worker.is_test_instruction("開発接続テスト")
    assert worker.is_test_instruction("接続テスト")
    assert worker.is_test_instruction("動作確認")
    assert worker.is_test_instruction("疎通確認")
    assert worker.is_test_instruction("workflow-test")
    assert worker.is_test_instruction("connection test")
    assert not worker.is_test_instruction("app.pyのバグを修正")
    assert not worker.is_test_instruction(
        "scripts/line_development.py に「LINE自動開発テスト」のコメントを1行追加して"
    )
    assert not worker.is_test_instruction(
        "README.md に「自動開発テスト」を1行追加して"
    )


def test_choose_file_routes_operational_validation_to_e2e_harness(monkeypatch):
    def forbidden_ask(*args, **kwargs):
        raise AssertionError("operational validation must not use generic model file selection")

    monkeypatch.setattr(worker, "ask", forbidden_ask)
    files = [
        "core/line_development_runtime.py",
        "tests/test_line_development.py",
        "tests/test_app_development_dispatch.py",
    ]

    for instruction in (
        "LINE AI Secretaryの自動開発基盤を実運用テストしてください",
        "自動開発基盤の実運用検証をしてください",
        "分散AI基盤検証を実施してください",
    ):
        assert worker.choose_file(FakeClient([]), instruction, files) == (
            "tests/test_line_development.py"
        )


def test_choose_file_rejects_unknown_path():
    client = FakeClient([json.dumps({"file": "missing.py"})])
    assert worker.choose_file(client, "test", ["app.py"]) is None


def test_extract_explicit_path_selects_named_safe_file_without_ai():
    files = ["README.md", "app.py"]
    assert worker._extract_explicit_path("README.md の先頭を更新", files) == "README.md"


def test_choose_file_uses_explicit_safe_target_without_ai():
    client = FakeClient([])
    assert worker.choose_file(client, "README.md の先頭を更新", ["README.md", "app.py"]) == "README.md"
    assert client.chat.completions.responses == []


def test_choose_file_falls_back_to_explicit_path_when_llm_returns_null():
    client = FakeClient([json.dumps({"file": None})])
    assert worker.choose_file(client, "README.mdの説明を直して", ["README.md", "app.py"]) == "README.md"


def test_choose_file_falls_back_to_explicit_path_on_invalid_json():
    client = FakeClient(["not json at all"])
    assert worker.choose_file(client, "README.mdを更新して", ["README.md", "app.py"]) == "README.md"


def test_choose_file_fallback_ignores_paths_not_in_allowed_list():
    client = FakeClient([json.dumps({"file": None})])
    assert worker.choose_file(client, "config.pyを直して", ["app.py"]) is None


def test_choose_file_fallback_refuses_ambiguous_multi_file_instructions():
    client = FakeClient([json.dumps({"file": None})])
    assert worker.choose_file(
        client, "app.pyとREADME.mdの両方を更新して", ["app.py", "README.md"]
    ) is None


def test_choose_file_fallback_does_not_override_a_valid_llm_selection():
    client = FakeClient([json.dumps({"file": "app.py"})])
    assert worker.choose_file(
        client, "README.mdも参考にしつつapp.pyを直して", ["app.py", "README.md"]
    ) == "app.py"


def test_choose_file_fallback_ignores_filenames_absent_from_repo():
    client = FakeClient([json.dumps({"file": None})])
    assert worker.choose_file(client, "missing.pyを直して", ["app.py"]) is None


def test_extract_explicit_path_excludes_protected_files():
    files = [".github/workflows/line-development.yml", "app.py"]
    assert worker._extract_explicit_path(".github/workflows/line-development.yml を変更", files) is None


def test_extract_explicit_path_rejects_multiple_named_files():
    files = ["README.md", "app.py"]
    assert worker._extract_explicit_path("README.md と app.py を変更", files) is None


def test_validate_plan_rejects_change_outside_selected_file():
    plan = {"no_change": False, "changes": [{"file": "README.md", "old": "a", "new": "b"}]}
    assert worker.validate_plan(plan, "app.py") == (False, "change_outside_selected_file")


def test_validate_plan_rejects_protected_selected_file():
    plan = {"no_change": False, "changes": [{"file": "line_development.py", "old": "a", "new": "b"}]}
    assert worker.validate_plan(plan, "line_development.py") == (
        False,
        "protected_file:line_development.py",
    )


def test_validate_plan_rejects_standalone_diff_markers_in_replacement():
    plan = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "x", "new": "safe\n+\nchange"}],
    }
    assert worker.validate_plan(plan, "app.py") == (
        False,
        "diff_marker_in_replacement",
    )


def test_validate_plan_accepts_no_change():
    assert worker.validate_plan({"no_change": True}, "app.py") == (True, "no_change")


def test_repair_anchor_plan_receives_ambiguity_and_returns_plan():
    rejected = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "TARGET", "new": "REPLACED"}],
    }
    response = json.dumps(
        {
            "no_change": False,
            "changes": [
                {
                    "file": "app.py",
                    "old": "def target():\n    TARGET\n    return True\n",
                    "new": "def target():\n    REPLACED\n    return True\n",
                }
            ],
        }
    )
    client = FakeClient([response])

    plan = worker.repair_anchor_plan(
        client,
        "app.py の対象を修正",
        "app.py",
        "def target():\n    TARGET\n    return True\n",
        rejected,
        "anchor_count_app.py:2",
    )

    assert plan["changes"][0]["old"].count("TARGET") == 1

def test_repair_size_plan_returns_small_edit():
    rejected = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "old", "new": "x" * 2000}],
    }
    response = json.dumps(
        {
            "no_change": False,
            "changes": [
                {
                    "file": "app.py",
                    "old": "def target():\n    old\n",
                    "new": "def target():\n    new\n",
                }
            ],
        }
    )
    client = FakeClient([response])

    plan = worker.repair_size_plan(
        client,
        "app.py の対象を最小修正",
        "app.py",
        "def target():\n    old\n",
        rejected,
        "change_too_large_new",
    )

    assert worker.validate_plan(plan, "app.py") == (True, "app.py")


def test_validate_plan_with_bounded_repairs_calls_size_repair_once():
    chosen = "tests/test_management_router.py"
    rejected = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "old", "new": "x" * 2000}],
    }
    response = json.dumps(
        {
            "no_change": False,
            "changes": [
                {"file": chosen, "old": "def target():\n    old\n", "new": "def target():\n    new\n"}
            ],
        }
    )
    client = FakeClient([response])

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        client,
        "テストを最小修正",
        chosen,
        rejected,
        "def target():\n    old\n",
    )

    assert ok
    assert detail == chosen
    assert plan["changes"][0]["new"] == "def target():\n    new\n"



def test_apply_plan_with_bounded_anchor_repair_recovers_once(monkeypatch, tmp_path):
    target = tmp_path / "app.py"
    target.write_text("exact\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    rejected = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "missing", "new": "replacement"}],
    }
    repaired = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "exact", "new": "replacement"}],
    }
    calls = []

    client = FakeClient([])
    monkeypatch.setattr(worker, "repair_anchor_plan", lambda *args: calls.append("repair") or repaired)

    plan, ok, detail, touched = worker.apply_plan_with_bounded_anchor_repair(
        client,
        "app.py を最小修正",
        "app.py",
        rejected,
        "exact\n",
    )

    assert ok
    assert detail == "applied"
    assert touched == ["app.py"]
    assert calls == ["repair"]
    assert plan == repaired
    assert target.read_text(encoding="utf-8") == "replacement\n"


def test_apply_plan_with_bounded_anchor_repair_size_repairs_once(monkeypatch, tmp_path):
    target = tmp_path / "app.py"
    target.write_text("exact\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    rejected = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "missing", "new": "replacement"}],
    }
    oversized = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "exact", "new": "x" * 2000}],
    }
    repaired = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "exact", "new": "replacement"}],
    }
    calls = []
    monkeypatch.setattr(worker, "repair_anchor_plan", lambda *args: oversized)
    monkeypatch.setattr(
        worker,
        "repair_size_plan",
        lambda *args: calls.append("size") or repaired,
    )

    plan, ok, detail, touched = worker.apply_plan_with_bounded_anchor_repair(
        FakeClient([]),
        "app.py を最小修正",
        "app.py",
        rejected,
        "exact\n",
    )

    assert ok
    assert detail == "applied"
    assert touched == ["app.py"]
    assert calls == ["size"]
    assert plan == repaired
    assert target.read_text(encoding="utf-8") == "replacement\n"


def test_apply_plan_with_bounded_anchor_repair_rejects_unrepairable_size(monkeypatch, tmp_path):
    target = tmp_path / "app.py"
    original = "exact\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    rejected = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "missing", "new": "replacement"}],
    }
    oversized = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "exact", "new": "x" * 2000}],
    }
    calls = []
    monkeypatch.setattr(worker, "repair_anchor_plan", lambda *args: oversized)
    monkeypatch.setattr(
        worker,
        "repair_size_plan",
        lambda *args: calls.append("size") or oversized,
    )

    plan, ok, detail, touched = worker.apply_plan_with_bounded_anchor_repair(
        FakeClient([]),
        "app.py を最小修正",
        "app.py",
        rejected,
        original,
    )

    assert not ok
    assert detail == "change_too_large"
    assert touched == []
    assert calls == ["size"]
    assert plan == oversized
    assert target.read_text(encoding="utf-8") == original


def test_apply_plan_with_bounded_anchor_size_repair_rejects_no_change(monkeypatch, tmp_path):
    target = tmp_path / "app.py"
    original = "exact\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    rejected = {"no_change": False, "changes": [{"file": "app.py", "old": "missing", "new": "x"}]}
    oversized = {"no_change": False, "changes": [{"file": "app.py", "old": "exact", "new": "x" * 2000}]}
    no_change = {"no_change": True, "changes": []}
    calls = []
    monkeypatch.setattr(worker, "repair_anchor_plan", lambda *args: oversized)
    monkeypatch.setattr(worker, "repair_size_plan", lambda *args: calls.append("size") or no_change)

    plan, ok, detail, touched = worker.apply_plan_with_bounded_anchor_repair(
        FakeClient([]), "app.py を最小修正", "app.py", rejected, original
    )

    assert not ok
    assert detail == "no_change"
    assert touched == []
    assert calls == ["size"]
    assert plan == no_change
    assert target.read_text(encoding="utf-8") == original


def test_apply_plan_with_bounded_anchor_size_repair_rejects_invalid_file(monkeypatch, tmp_path):
    target = tmp_path / "app.py"
    original = "exact\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    rejected = {"no_change": False, "changes": [{"file": "app.py", "old": "missing", "new": "x"}]}
    oversized = {"no_change": False, "changes": [{"file": "app.py", "old": "exact", "new": "x" * 2000}]}
    invalid = {"no_change": False, "changes": [{"file": "other.py", "old": "a", "new": "b"}]}
    calls = []
    monkeypatch.setattr(worker, "repair_anchor_plan", lambda *args: oversized)
    monkeypatch.setattr(worker, "repair_size_plan", lambda *args: calls.append("size") or invalid)

    plan, ok, detail, touched = worker.apply_plan_with_bounded_anchor_repair(
        FakeClient([]), "app.py を最小修正", "app.py", rejected, original
    )

    assert not ok
    assert detail == "change_outside_selected_file"
    assert touched == []
    assert calls == ["size"]
    assert plan == invalid
    assert target.read_text(encoding="utf-8") == original


def test_apply_plan_with_bounded_anchor_repair_retries_non_unique_anchor(monkeypatch, tmp_path):
    target = tmp_path / "app.py"
    target.write_text("x\nx\nexact\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    rejected = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "missing", "new": "replacement"}],
    }
    ambiguous = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "x", "new": "y"}],
    }
    repaired = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "exact", "new": "replacement"}],
    }
    calls = []

    client = FakeClient([])
    def repair(*args):
        calls.append("repair")
        return ambiguous if len(calls) == 1 else repaired
    monkeypatch.setattr(worker, "repair_anchor_plan", repair)

    plan, ok, detail, touched = worker.apply_plan_with_bounded_anchor_repair(
        client,
        "app.py を最小修正",
        "app.py",
        rejected,
        "x\nx\nexact\n",
    )

    assert ok
    assert detail == "applied"
    assert touched == ["app.py"]
    assert calls == ["repair", "repair"]
    assert plan == repaired
    assert target.read_text(encoding="utf-8") == "x\nx\nreplacement\n"



def test_apply_plan_requires_unique_anchor(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    target = tmp_path / "app.py"
    target.write_text("x\nx\n", encoding="utf-8")
    plan = {"no_change": False, "changes": [{"file": "app.py", "old": "x", "new": "y"}]}
    ok, detail, touched = worker.apply_plan(plan)
    assert not ok
    assert detail == "anchor_count_app.py:2"
    assert touched == []
    assert target.read_text(encoding="utf-8") == "x\nx\n"


def test_apply_plan_changes_one_exact_anchor(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    target = tmp_path / "app.py"
    target.write_text("before\nTARGET\nafter\n", encoding="utf-8")
    plan = {"no_change": False, "changes": [{"file": "app.py", "old": "TARGET", "new": "REPLACED"}]}
    ok, detail, touched = worker.apply_plan(plan)
    assert ok and detail == "applied"
    assert touched == ["app.py"]
    assert "REPLACED" in target.read_text(encoding="utf-8")


def test_run_tests_executes_full_pytest_suite(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, timeout=900, input_text=None, env=None):
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "run", fake_run)

    passed, output = worker.run_tests([])

    assert passed
    assert any(cmd[:4] == [worker.sys.executable, "-m", "pytest", "-q"] for cmd, _ in calls)
    pytest_call, pytest_env = next((cmd, env) for cmd, env in calls if cmd[2:] == ["pytest", "-q", "--tb=native"])
    assert pytest_call == [worker.sys.executable, "-m", "pytest", "-q", "--tb=native"]
    assert pytest_env is not None
    assert not any(
        key.upper() in {
            "GH_TOKEN", "GITHUB_TOKEN", "GROQ_API_KEY", "HERMES_GROQ_API_KEY",
            "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "SLACK_WEBHOOK_URL",
            "GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON", "GOOGLE_APPLICATION_CREDENTIALS",
            "GOOGLE_SHEETS_SPREADSHEET_ID", "LINE_CHANNEL_ACCESS_TOKEN",
            "LINE_CHANNEL_SECRET",
        }
        or key.upper().endswith(("_TOKEN", "_API_KEY", "_SECRET", "_PASSWORD", "_CREDENTIALS"))
        or any(marker in key.upper() for marker in ("TOKEN", "API_KEY", "SECRET", "PASSWORD", "CREDENTIAL", "ACCESS_KEY", "PRIVATE_KEY", "WEBHOOK"))
        for key in pytest_env
    )
    assert "full pytest:" in output


def test_policy_admission_runs_only_one_target_through_shared_sandbox(monkeypatch, tmp_path):
    from scripts import autonomous_test_sandbox

    calls = []
    target = tmp_path / "tests" / "test_stocks.py"
    target.parent.mkdir(parents=True)
    target.write_text("def test_placeholder(): pass\n", encoding="utf-8")

    def fake_sandbox(repository, test_path, timeout=900):
        calls.append((repository, test_path, timeout))
        return subprocess.CompletedProcess(
            ["sandboxed-pytest"], 0, stdout="1 passed", stderr=""
        )

    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(autonomous_test_sandbox, "run_sandboxed_pytest", fake_sandbox)
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_stocks.py"]')
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-leak")

    passed, output = worker.run_tests(["tests/test_stocks.py"], full_suite=True)

    assert passed
    assert calls == [(tmp_path, "tests/test_stocks.py", 900)]
    assert "GITHUB_TOKEN" not in os.environ.get("SANDBOX_TEST_ENV", "")
    assert "isolated pytest:" in output


def test_policy_admission_rejects_multiple_or_mismatched_test_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker.shutil, "which", lambda name: "/usr/bin/bwrap")
    monkeypatch.setenv("AUTONOMOUS_TEST_ADMISSION_POLICY", "true")
    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_stocks.py", "tests/test_other.py"]')

    passed, output = worker.run_tests(["tests/test_stocks.py"], full_suite=False)

    assert not passed
    assert output == "isolated_policy_test_blocked:target_not_allowlisted"

def test_run_tests_can_verify_only_allowlisted_target_for_no_change(monkeypatch, tmp_path):
    calls = []

    def fake_run(cmd, timeout=900, input_text=None, env=None):
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, 0, stdout="1 passed", stderr="")

    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "run", fake_run)

    passed, output = worker.run_tests(["tests/test_ai_speaker.py"], full_suite=False)

    assert passed
    pytest_call, pytest_env = next((cmd, env) for cmd, env in calls if cmd[2:] and cmd[2] == "pytest")
    assert pytest_call == [
        worker.sys.executable, "-m", "pytest", "-q", "--tb=native",
        "tests/test_ai_speaker.py",
    ]
    assert pytest_env is not None
    assert "targeted pytest:" in output


def test_worker_entrypoint_is_executable():
    env = os.environ.copy()
    env.pop("DEV_INSTRUCTION", None)
    env.pop("GROQ_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, "scripts/line_development_worker_v2.py"],
        cwd=worker.ROOT,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 2
    assert "No development instruction supplied." in proc.stdout


def test_build_plan_system_prompt_constrains_to_selected_file_and_diff_markers(monkeypatch):
    recorded = {}

    def fake_ask(client, system, prompt, max_tokens=1024):
        recorded["system"] = system
        recorded["prompt"] = prompt
        return json.dumps({"no_change": True})

    monkeypatch.setattr(worker, "ask", fake_ask)
    client = FakeClient([])
    chosen = "uhip/tests/test_schema_contracts.py"

    plan = worker.build_plan(client, "テストを追加して", chosen, "context_text")

    assert plan == {"no_change": True}
    sys_prompt = recorded["system"]
    assert f"The ONLY editable file is: {chosen}" in sys_prompt
    assert f'changes[0]["file"] must be exactly "{chosen}"' in sys_prompt
    assert "The new field is replacement text only" in sys_prompt
    assert "never include unified-diff markers" in sys_prompt
    assert 'return {"no_change":true}' in sys_prompt
    user_prompt = recorded["prompt"]
    assert f"Selected file (ONLY editable file):\n{chosen}" in user_prompt


def test_context_for_preserves_both_ends_with_small_size_overflow(monkeypatch, tmp_path):
    content = "HEAD-MARKER\n" + ("x" * (worker.MAX_FILE_CHARS + 100)) + "\nTAIL-MARKER\n"
    target = tmp_path / "sample.py"
    target.write_text(content, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    context = worker.context_for("sample.py")

    assert len(context) <= worker.MAX_FILE_CHARS
    assert context.startswith("HEAD-MARKER\n")
    assert "middle omitted; context bounded" in context
    assert context.endswith("TAIL-MARKER\n")


def test_context_for_keeps_both_ends_when_file_is_far_over_limit(monkeypatch, tmp_path):
    content = "HEAD-MARKER\n" + ("x" * (worker.MAX_FILE_CHARS + 10000)) + "\nTAIL-MARKER\n"
    target = tmp_path / "sample.py"
    target.write_text(content, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    context = worker.context_for("sample.py")

    assert len(context) <= worker.MAX_FILE_CHARS
    assert context.startswith("HEAD-MARKER\n")
    assert "middle omitted; context bounded" in context
    assert context.endswith("TAIL-MARKER\n")



def test_repair_invalid_old_new_plan_accepts_validation_error(monkeypatch):
    captured = {}

    def fake_ask(client, system, prompt, max_tokens):
        captured["prompt"] = prompt
        return json.dumps({"no_change": True})

    monkeypatch.setattr(worker, "ask", fake_ask)
    result = worker.repair_invalid_old_new_plan(
        FakeClient([]),
        "instruction",
        "app.py",
        "current context",
        {"malformed": True},
        "invalid_old_new",
    )

    assert result == {"no_change": True}
    assert "Validation error:\ninvalid_old_new" in captured["prompt"]


def test_validate_plan_with_bounded_repairs_recovers_invalid_old_new_once(monkeypatch):
    chosen = "tests/test_management_router.py"
    rejected = {
        "no_change": False,
        "changes": [{"file": chosen, "old": None, "new": "replacement"}],
    }
    repaired = {
        "no_change": False,
        "changes": [
            {
                "file": chosen,
                "old": "def target():\n    old\n",
                "new": "def target():\n    new\n",
            }
        ],
    }
    calls = []
    monkeypatch.setattr(
        worker,
        "repair_invalid_old_new_plan",
        lambda *args: calls.append("repair") or repaired,
    )

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        FakeClient([]),
        "テストを最小修正",
        chosen,
        rejected,
        "def target():\n    old\n",
    )

    assert ok
    assert detail == chosen
    assert plan == repaired
    assert calls == ["repair"]


def test_validate_plan_with_bounded_repairs_rejects_unsafe_invalid_old_new_repair(monkeypatch):
    chosen = "tests/test_management_router.py"
    rejected = {
        "no_change": False,
        "changes": [{"file": chosen, "old": None, "new": "replacement"}],
    }
    unsafe = {
        "no_change": False,
        "changes": [{"file": "app.py", "old": "old", "new": "new"}],
    }
    calls = []
    monkeypatch.setattr(
        worker,
        "repair_invalid_old_new_plan",
        lambda *args: calls.append("repair") or unsafe,
    )

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        FakeClient([]),
        "テストを最小修正",
        chosen,
        rejected,
        "def target():\n    old\n",
    )

    assert not ok
    assert detail == "change_outside_selected_file"
    assert plan == rejected
    assert calls == ["repair"]


def test_not_run_queue_regression_task_uses_deterministic_target():
    from core.line_development_runtime import _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS

    assert _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[
        "continuous-loop-not-run-does-not-continue-regression"
    ] == "tests/test_continuous_distributed_loop_workflow.py"

    from core.line_development_runtime import _deterministic_autonomous_test_plan

    plan, error = _deterministic_autonomous_test_plan(
        "tests/test_continuous_distributed_loop_workflow.py",
        "continuous-loop-not-run-does-not-continue-regression",
    )
    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert plan["no_change"] is True

def test_queue_progress_not_run_task_uses_deterministic_target():
    from core.line_development_runtime import _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS

    task_id = "queue-progress-excludes-not-run-results-regression"
    target = "tests/test_distributed_loop_queue_progress.py"
    assert _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[task_id] == target

    from core.line_development_runtime import _deterministic_autonomous_test_plan

    plan, error = _deterministic_autonomous_test_plan(target, task_id)
    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    if plan["no_change"]:
        # The autonomous worker may already have applied the guarded test before pytest.
        assert "def test_progress_does_not_count_not_run_result_as_completion(" in open(
            "tests/test_distributed_loop_queue_progress.py", encoding="utf-8"
        ).read()
    else:
        assert "test_progress_does_not_count_not_run_result_as_completion" in plan["changes"][0]["new"]



def test_default_local_completion_budget_is_bounded():
    # Bound local inference output to avoid unbounded generation.
    assert worker.MAX_RESPONSE_TOKENS == 2500


def test_repair_invalid_change_count_plan_requests_single_change(monkeypatch):
    chosen = "tests/test_example.py"
    rejected = {"no_change": False, "changes": []}
    repaired = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "def test_old():\n    pass\n", "new": "def test_new():\n    pass\n"}],
    }
    captured = {}

    def fake_ask(client, system, prompt, max_tokens):
        captured["system"] = system
        captured["prompt"] = prompt
        return json.dumps(repaired)

    monkeypatch.setattr(worker, "ask", fake_ask)
    result = worker.repair_invalid_change_count_plan(
        FakeClient([]), "Add one regression test", chosen, "def test_old():\n    pass\n", rejected
    )

    assert result == repaired
    assert "exactly one changes object" in captured["system"]
    assert chosen in captured["prompt"]
    assert "invalid_change_count" in captured["prompt"]


def test_bounded_repairs_recovers_invalid_change_count_once(monkeypatch):
    chosen = "tests/test_management_router.py"
    rejected = {"no_change": False, "changes": []}
    repaired = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "old", "new": "new"}],
    }
    calls = []
    monkeypatch.setattr(
        worker, "repair_invalid_change_count_plan", lambda *args: calls.append(1) or repaired
    )

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        FakeClient([]), "Add one regression test", chosen, rejected, "old"
    )

    assert ok
    assert detail == chosen
    assert plan == repaired
    assert calls == [1]


def test_bounded_repairs_fails_closed_if_invalid_change_count_repair_returns_no_change(monkeypatch):
    chosen = "tests/test_management_router.py"
    rejected = {"no_change": False, "changes": []}
    calls = []
    monkeypatch.setattr(
        worker, "repair_invalid_change_count_plan",
        lambda *args: calls.append(1) or {"no_change": True},
    )

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        FakeClient([]), "Add one regression test", chosen, rejected, "old"
    )

    assert not ok
    assert detail == "invalid_change_count_repair_failed"
    assert plan == rejected
    assert calls == [1]


def test_bounded_repairs_rejects_invalid_change_count_repair_for_other_file(monkeypatch):
    chosen = "tests/test_management_router.py"
    rejected = {"no_change": False, "changes": []}
    unsafe = {"no_change": False, "changes": [{"file": "app.py", "old": "old", "new": "new"}]}
    monkeypatch.setattr(worker, "repair_invalid_change_count_plan", lambda *args: unsafe)

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        FakeClient([]), "Add one regression test", chosen, rejected, "old"
    )

    assert not ok
    assert detail == "invalid_change_count_repair_failed"
    assert plan == rejected


def test_validate_plan_size_boundaries_are_exact():
    chosen = "app.py"
    accepted = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "o" * 1200, "new": "n" * 1800}],
    }
    too_large_old = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "o" * 1201, "new": "n"}],
    }
    too_large_new = {
        "no_change": False,
        "changes": [{"file": chosen, "old": "o", "new": "n" * 1801}],
    }

    assert worker.validate_plan(accepted, chosen) == (True, chosen)
    assert worker.validate_plan(too_large_old, chosen) == (False, "change_too_large")
    assert worker.validate_plan(too_large_new, chosen) == (False, "change_too_large")


def test_apply_anchor_size_repair_is_used_only_once_across_anchor_retries(monkeypatch, tmp_path):
    target = tmp_path / "app.py"
    original = "x\nx\nexact\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    rejected = {"no_change": False, "changes": [{"file": "app.py", "old": "missing", "new": "replacement"}]}
    oversized = {"no_change": False, "changes": [{"file": "app.py", "old": "exact", "new": "z" * 2000}]}
    size_repaired_but_ambiguous = {"no_change": False, "changes": [{"file": "app.py", "old": "x", "new": "y"}]}
    anchor_calls = []
    size_calls = []

    def repair_anchor(*args):
        anchor_calls.append(1)
        return oversized if len(anchor_calls) == 1 else size_repaired_but_ambiguous

    def repair_size(*args):
        size_calls.append(1)
        return size_repaired_but_ambiguous

    monkeypatch.setattr(worker, "repair_anchor_plan", repair_anchor)
    monkeypatch.setattr(worker, "repair_size_plan", repair_size)

    plan, ok, detail, touched = worker.apply_plan_with_bounded_anchor_repair(
        FakeClient([]), "app.py を最小修正", "app.py", rejected, original
    )

    assert not ok
    assert detail == "anchor_count_app.py:3"
    assert touched == []
    assert len(anchor_calls) == worker.MAX_APPLY_REPAIR_ATTEMPTS
    assert size_calls == [1]
    assert plan == size_repaired_but_ambiguous
    assert target.read_text(encoding="utf-8") == original



def test_test_file_plan_rejects_rewriting_existing_assertions(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_contract():\n    assert route() == 'english'\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    plan = {
        "no_change": False,
        "changes": [{
            "file": "tests/test_sample.py",
            "old": "assert route() == 'english'",
            "new": "assert route() == 'general'",
        }],
    }

    assert worker.validate_plan(plan, "tests/test_sample.py") == (
        False, "existing_test_modified"
    )


def test_test_file_plan_allows_adding_a_new_test_without_changing_existing_tests(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_contract():\n    assert route() == 'english'\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    addition = "\n\ndef test_new_regression():\n    assert route() == 'general'\n"
    plan = {
        "no_change": False,
        "changes": [{
            "file": "tests/test_sample.py",
            "old": original,
            "new": original + addition,
        }],
    }

    assert worker.validate_plan(plan, "tests/test_sample.py") == (
        True, "tests/test_sample.py"
    )



def test_bounded_repair_recovers_rejected_test_rewrite_with_one_additive_test(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_contract():\n    assert route() == 'english'\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    chosen = "tests/test_sample.py"
    rejected = {
        "no_change": False,
        "changes": [{
            "file": chosen,
            "old": "assert route() == 'english'",
            "new": "assert route() == 'general'",
        }],
    }
    addition = "\n\ndef test_new_regression():\n    assert route() == 'general'\n"
    repaired = {
        "no_change": False,
        "changes": [{"file": chosen, "old": original, "new": original + addition}],
    }
    client = FakeClient([json.dumps(repaired)])

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        client, "Add one focused regression test", chosen, rejected, original
    )

    assert ok
    assert detail == chosen
    assert plan == repaired
    assert target.read_text(encoding="utf-8") == original
    assert worker._adds_exactly_one_test(chosen, original, original + addition)


def test_bounded_repair_salvages_one_new_test_without_rewriting_existing_tests(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_contract():\n    assert route() == 'english'\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    chosen = "tests/test_sample.py"
    rejected = {
        "no_change": False,
        "changes": [{
            "file": chosen,
            "old": "assert route() == 'english'",
            "new": "assert route() == 'general'",
        }],
    }
    unsafe_repair = {
        "no_change": False,
        "changes": [{
            "file": chosen,
            "old": original,
            "new": (
                "def test_contract():\n    assert route() == 'general'\n"
                "\ndef test_new_regression():\n    assert route() == 'general'\n"
            ),
        }],
    }

    plan, ok, detail = worker.validate_plan_with_bounded_repairs(
        FakeClient([json.dumps(unsafe_repair)]),
        "Add one focused regression test",
        chosen,
        rejected,
        original,
    )

    assert ok
    assert detail == chosen
    change = plan["changes"][0]
    assert change["file"] == chosen
    assert change["new"].endswith("def test_new_regression():\n    assert route() == 'general'\n")
    assert worker._adds_exactly_one_test(chosen, change["old"], change["new"])
    assert target.read_text(encoding="utf-8") == original


def test_additive_test_salvage_rejects_multiple_new_test_functions(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_contract():\n    assert route() == 'english'\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    chosen = "tests/test_sample.py"
    rewritten = {
        "no_change": False,
        "changes": [{
            "file": chosen,
            "old": original,
            "new": (
                "def test_contract():\n    assert route() == 'general'\n"
                "\ndef test_new_one():\n    assert route() == 'general'\n"
                "\ndef test_new_two():\n    assert route() == 'general'\n"
            ),
        }],
    }

    assert worker._salvage_additive_test_plan(chosen, rewritten) is None
    assert target.read_text(encoding="utf-8") == original



def test_append_only_test_plan_constructs_eof_patch_without_rewriting_existing_tests(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert normalize(' aapl ') == 'AAPL'\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    generated = "def test_blank_ticker_is_rejected():\n    assert normalize('   ') == ''\n"

    plan, error = worker.build_append_only_test_plan(
        FakeClient([generated]),
        "Add one boundary regression for a blank ticker",
        "tests/test_sample.py",
        original,
    )

    assert error == ""
    assert plan is not None
    assert plan["source"] == "append_only_review_task"
    change = plan["changes"][0]
    assert change["file"] == "tests/test_sample.py"
    assert len(change["old"]) <= 1200
    assert len(change["new"]) <= 1800
    candidate = original.replace(change["old"], change["new"], 1)
    assert candidate.startswith(original)
    assert "def test_blank_ticker_is_rejected():" in candidate
    assert worker.validate_plan(plan, "tests/test_sample.py") == (True, "tests/test_sample.py")
    assert target.read_text(encoding="utf-8") == original



def test_append_only_test_plan_retries_invalid_model_output_once(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    generated = (
        "def test_blank_ticker_is_rejected():\n"
        "    assert normalize('   ') == ''\n"
    )
    client = FakeClient(["\x60\x60\x60python\npass\n\x60\x60\x60", generated])

    plan, error = worker.build_append_only_test_plan(
        client,
        "Add one boundary regression for a blank ticker",
        "tests/test_sample.py",
        original,
    )

    assert error == ""
    assert plan is not None
    assert plan["source"] == "append_only_review_task"
    assert "def test_blank_ticker_is_rejected():" in plan["changes"][0]["new"]
    assert client.chat.completions.responses == []
    assert target.read_text(encoding="utf-8") == original


def test_append_only_test_plan_accepts_fenced_function_with_leading_comment(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    fenced = (
        "\x60\x60\x60python\n"
        "# A harmless model note before the test.\n"
        "def test_new_boundary():\n"
        "    assert True\n"
        "\x60\x60\x60"
    )

    plan, error = worker.build_append_only_test_plan(
        FakeClient([fenced]),
        "Add one focused boundary regression",
        "tests/test_sample.py",
        original,
    )

    assert error == ""
    assert plan is not None
    assert "def test_new_boundary():" in plan["changes"][0]["new"]
    assert target.read_text(encoding="utf-8") == original


def test_append_only_test_plan_unwraps_fenced_function_after_retry(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    malformed = "\x60\x60\x60python\npass\n\x60\x60\x60"
    fenced_function = (
        "\x60\x60\x60python\n"
        "def test_new_boundary():\n"
        "    assert True\n"
        "\x60\x60\x60"
    )

    plan, error = worker.build_append_only_test_plan(
        FakeClient([malformed, fenced_function]),
        "Add one focused boundary regression",
        "tests/test_sample.py",
        original,
    )

    assert error == ""
    assert plan is not None
    assert "def test_new_boundary():" in plan["changes"][0]["new"]
    assert target.read_text(encoding="utf-8") == original


def test_append_only_test_plan_still_rejects_non_function_inside_fence(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    fenced = "\x60\x60\x60python\npass\n\x60\x60\x60"

    plan, error = worker.build_append_only_test_plan(
        FakeClient([fenced, fenced]),
        "Add one focused boundary regression",
        "tests/test_sample.py",
        original,
    )

    assert plan is None
    assert error == "append_only_test_output_invalid_after_retry:markdown_fence"
    assert target.read_text(encoding="utf-8") == original


def test_append_only_test_plan_retries_unsupported_no_change_once(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    generated = (
        "def test_blank_ticker_is_rejected():\n"
        "    assert normalize('   ') == ''\n"
    )
    client = FakeClient(["NO_CHANGE", generated])

    plan, error = worker.build_append_only_test_plan(
        client,
        "Add one boundary regression for a blank ticker",
        "tests/test_sample.py",
        original,
    )

    assert error == ""
    assert plan is not None
    assert plan.get("no_change") is not True
    change = plan["changes"][0]
    candidate = original.replace(change["old"], change["new"], 1)
    assert candidate.startswith(original)
    assert "def test_blank_ticker_is_rejected():" in candidate
    assert client.chat.completions.responses == []


def test_append_only_test_plan_adds_only_allowlisted_stock_import(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_stocks.py"
    target.parent.mkdir()
    original = "from agents.stocks.node import StocksAgent\n\n\ndef test_existing():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    generated = (
        "def test_safe_stock_quote_boundary():\n"
        "    assert safe_stock_quote is not None\n"
        "    assert StockQuote is not None\n"
    )

    plan, error = worker.build_append_only_test_plan(
        FakeClient([generated]),
        "Add one deterministic regression for safe_stock_quote",
        "tests/test_stocks.py",
        original,
    )

    assert error == ""
    assert plan is not None
    change = plan["changes"][0]
    candidate = original.replace(change["old"], change["new"], 1)
    assert candidate.count("from core.stocks import StockQuote, safe_stock_quote") == 1
    assert "def test_safe_stock_quote_boundary():" in candidate
    assert worker.validate_plan(plan, "tests/test_stocks.py") == (True, "tests/test_stocks.py")

def test_append_only_test_plan_fails_closed_on_imports_and_multiple_functions(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    unsafe = "import os\n\ndef test_reads_environment():\n    assert os.getenv('TOKEN')\n"
    plan, error = worker.build_append_only_test_plan(
        FakeClient([unsafe]),
        "Add a regression test",
        "tests/test_sample.py",
        original,
    )
    assert plan is None
    assert error == "append_only_test_not_single_function"

    multiple = (
        "def test_first():\n    assert True\n\n"
        "def test_second():\n    assert True\n"
    )
    plan, error = worker.build_append_only_test_plan(
        FakeClient([multiple]),
        "Add a regression test",
        "tests/test_sample.py",
        original,
    )
    assert plan is None
    assert error == "append_only_test_not_single_function"
    assert target.read_text(encoding="utf-8") == original



def test_append_only_test_plan_rejects_preimported_process_and_network_modules(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    for generated in (
        "def test_reads_environment():\n    assert os.getenv('TOKEN')\n",
        "def test_starts_process():\n    subprocess.run(['echo', 'unsafe'])\n",
        "def test_calls_network():\n    requests.get('https://example.invalid')\n",
    ):
        plan, error = worker.build_append_only_test_plan(
            FakeClient([generated]),
            "Add a regression test",
            "tests/test_sample.py",
            original,
        )
        assert plan is None
        assert error == "append_only_test_unsafe_operation"

    assert target.read_text(encoding="utf-8") == original




def test_append_only_test_plan_rejects_dunder_attribute_traversal(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    generated = "def test_escapes_restrictions():\n    assert ().__class__.__base__\n"
    plan, error = worker.build_append_only_test_plan(
        FakeClient([generated]),
        "Add a regression test",
        "tests/test_sample.py",
        original,
    )

    assert plan is None
    assert error == "append_only_test_unsafe_operation"
    assert target.read_text(encoding="utf-8") == original


def test_append_only_test_plan_rejects_os_and_filesystem_calls(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    original = "def test_existing_contract():\n    assert True\n"
    target.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    generated = "def test_reads_file():\n    assert open('secret.txt').read()\n"
    plan, error = worker.build_append_only_test_plan(
        FakeClient([generated]),
        "Add a regression test",
        "tests/test_sample.py",
        original,
    )

    assert plan is None
    assert error == "append_only_test_unsafe_operation"
    assert target.read_text(encoding="utf-8") == original



def test_is_test_path_recognizes_root_nested_and_conftest_paths():
    assert worker.is_test_path("test_app.py")
    assert worker.is_test_path("tests/test_app.py")
    assert worker.is_test_path("uhip/tests/test_schema_contracts.py")
    assert worker.is_test_path("pkg/conftest.py")
    assert worker.is_test_path("pkg/sample_test.py")
    assert not worker.is_test_path("core/management_router.py")


def test_choose_file_excludes_tests_from_generic_model_candidates(monkeypatch):
    captured = {}

    def fake_ask(client, system, prompt, max_tokens=1024):
        captured["prompt"] = prompt
        return json.dumps({"file": "core/management_router.py"})

    monkeypatch.setattr(worker, "ask", fake_ask)
    files = [
        "tests/test_management_router.py",
        "uhip/tests/test_schema_contracts.py",
        "core/management_router.py",
    ]

    selected = worker.choose_file(
        FakeClient([]), "一般的なルーティング処理を改善してください", files
    )

    assert selected == "core/management_router.py"
    assert "core/management_router.py" in captured["prompt"]
    assert "tests/test_management_router.py" not in captured["prompt"]
    assert "uhip/tests/test_schema_contracts.py" not in captured["prompt"]


def test_choose_file_fails_closed_when_only_test_candidates_exist(monkeypatch):
    def forbidden_ask(*args, **kwargs):
        raise AssertionError("model must not be asked to select a test file")

    monkeypatch.setattr(worker, "ask", forbidden_ask)
    selected = worker.choose_file(
        FakeClient([]),
        "通常の実装を修正してください",
        ["tests/test_management_router.py", "uhip/tests/test_schema_contracts.py"],
    )
    assert selected is None


def test_existing_test_guard_covers_root_and_nested_test_files(monkeypatch, tmp_path):
    cases = [
        ("test_app.py", "def test_contract():\n    assert value() == 1\n"),
        ("uhip/tests/test_schema_contracts.py", "def test_contract():\n    assert value() == 1\n"),
    ]
    for relative_path, original in cases:
        target = tmp_path / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(original, encoding="utf-8")
        monkeypatch.setattr(worker, "ROOT", tmp_path)
        plan = {
            "no_change": False,
            "changes": [{
                "file": relative_path,
                "old": "assert value() == 1",
                "new": "assert value() == 2",
            }],
        }
        assert worker.validate_plan(plan, relative_path) == (
            False, "existing_test_modified"
        )



def test_apply_plan_rejects_empty_or_oversized_change_lists_without_writes(tmp_path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("before\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "MAX_FILES", 1)

    empty_ok, empty_detail, empty_touched = worker.apply_plan(
        {"no_change": False, "changes": []}
    )
    oversized_ok, oversized_detail, oversized_touched = worker.apply_plan(
        {
            "no_change": False,
            "changes": [
                {"file": "app.py", "old": "before", "new": "after"},
                {"file": "app.py", "old": "before", "new": "after-again"},
            ],
        }
    )

    assert (empty_ok, empty_detail, empty_touched) == (False, "invalid_change_count", [])
    assert (oversized_ok, oversized_detail, oversized_touched) == (
        False,
        "invalid_change_count",
        [],
    )
    assert target.read_text(encoding="utf-8") == "before\n"


def test_apply_plan_preflights_all_anchors_before_any_write(tmp_path, monkeypatch):
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("first-original\n", encoding="utf-8")
    second.write_text("second-original\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "MAX_FILES", 2)

    ok, detail, touched = worker.apply_plan(
        {
            "no_change": False,
            "changes": [
                {"file": "first.py", "old": "first-original", "new": "first-updated"},
                {"file": "second.py", "old": "missing-anchor", "new": "second-updated"},
            ],
        }
    )

    assert ok is False
    assert detail == "anchor_count_second.py:0"
    assert touched == []
    assert first.read_text(encoding="utf-8") == "first-original\n"
    assert second.read_text(encoding="utf-8") == "second-original\n"


def test_apply_plan_rejects_paths_outside_repository_root(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    ok, detail, touched = worker.apply_plan(
        {
            "no_change": False,
            "changes": [
                {"file": "../outside.py", "old": "before", "new": "after"}
            ],
        }
    )

    assert ok is False
    assert detail == "change_path_outside_root"
    assert touched == []



def test_apply_plan_rolls_back_target_when_write_fails_midway(tmp_path, monkeypatch):
    first = tmp_path / "first.py"
    second = tmp_path / "second.py"
    first.write_text("first-original\n", encoding="utf-8")
    second.write_text("second-original\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    monkeypatch.setattr(worker, "MAX_FILES", 2)

    original_write_text = type(second).write_text
    failed_once = False

    def partial_then_fail(path, data, *args, **kwargs):
        nonlocal failed_once
        if path == second and data.startswith("second-updated") and not failed_once:
            failed_once = True
            original_write_text(path, data[:6], *args, **kwargs)
            raise OSError("simulated interrupted write")
        return original_write_text(path, data, *args, **kwargs)

    monkeypatch.setattr(type(second), "write_text", partial_then_fail)

    ok, detail, touched = worker.apply_plan(
        {
            "no_change": False,
            "changes": [
                {"file": "first.py", "old": "first-original", "new": "first-updated"},
                {"file": "second.py", "old": "second-original", "new": "second-updated"},
            ],
        }
    )

    assert ok is False
    assert detail == "apply_write_failed:OSError"
    assert touched == ["first.py"]
    assert first.read_text(encoding="utf-8") == "first-original\n"
    assert second.read_text(encoding="utf-8") == "second-original\n"

def test_refill_deterministic_test_insertions_preserve_suffix_and_converge(tmp_path, monkeypatch):
    from core.line_development_runtime import _deterministic_autonomous_test_plan

    target = "tests/test_autonomous_task_refill.py"
    target_dir = tmp_path / "tests"
    target_dir.mkdir()
    target_path = target_dir / "test_autonomous_task_refill.py"
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    eof_anchor = '    assert queue.read_text(encoding="utf-8") == queue_before'
    unrelated_tail = "\n\n\ndef test_unrelated_tail_must_survive():\n    assert True\n"
    initial = (
        "from pathlib import Path\nimport json\nimport pytest\n\n"
        "def test_existing_refill_behavior():\n"
        "    queue = Path('queue.json')\n"
        "    queue_before = queue.read_text(encoding='utf-8')\n"
        + eof_anchor + unrelated_tail
    )

    def apply_task(source, task_id):
        target_path.write_text(source, encoding="utf-8")
        plan, error = _deterministic_autonomous_test_plan(target, task_id)
        assert error is None
        assert plan is not None and plan.get("no_change") is not True
        change = plan["changes"][0]
        assert change["file"] == target
        assert source.count(change["old"]) == 1
        return source.replace(change["old"], change["new"], 1)

    cli_task = "task-refill-cli-test-20261102"
    read_json_task = "task-refill-read-json-test-20261102"
    cli_then_read = apply_task(apply_task(initial, cli_task), read_json_task)
    read_then_cli = apply_task(apply_task(initial, read_json_task), cli_task)

    assert cli_then_read == read_then_cli
    assert cli_then_read.count("def test_unrelated_tail_must_survive():") == 1
    assert cli_then_read.endswith("    assert True\n")

def test_refill_cli_insertion_fails_closed_on_intervening_test(tmp_path, monkeypatch):
    from core.line_development_runtime import _deterministic_autonomous_test_plan

    target = "tests/test_autonomous_task_refill.py"
    target_dir = tmp_path / "tests"
    target_dir.mkdir()
    target_path = target_dir / "test_autonomous_task_refill.py"
    anchor = '    assert queue.read_text(encoding="utf-8") == queue_before'
    intervening = "\n\n\ndef test_existing_intervening_test():\n    assert True\n\n\n"
    source = (
        "from pathlib import Path\n"
        "def test_existing():\n"
        "    queue = Path('queue.json')\n"
        "    queue_before = queue.read_text(encoding='utf-8')\n"
        + anchor + intervening
        + "def test_read_json_rejects_non_object_root(tmp_path: Path):\n    pass\n"
    )
    target_path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = _deterministic_autonomous_test_plan(
        target, "task-refill-cli-test-20261102"
    )

    assert plan is None
    assert error == "deterministic_anchor_intervening_content:refill_cli"
    assert target_path.read_text(encoding="utf-8") == source


def test_safe_api_error_detail_preserves_only_allowlisted_local_model_error_code():
    error = worker.LocalModelError("local_model_response_content_missing")
    assert worker._safe_api_error_detail(error) == (
        "local_error=local_model_response_content_missing"
    )


def test_safe_api_error_detail_preserves_bounded_ollama_response_shape():
    error = worker.LocalModelError(
        "local_model_response_content_missing:"
        "ollama_message_keys=content,role,thinking:"
        "content_type=str:content_chars=0:thinking_chars=24:"
        "response_chars=-1:tool_calls=-1:done=True:done_reason=stop"
    )
    detail = worker._safe_api_error_detail(error)
    assert detail == (
        "local_error=local_model_response_content_missing:"
        "ollama_message_keys=content,role,thinking:"
        "content_type=str:content_chars=0:thinking_chars=24:"
        "response_chars=-1:tool_calls=-1:done=True:done_reason=stop"
    )


def test_safe_api_error_detail_rejects_untrusted_ollama_shape_suffix():
    error = worker.LocalModelError(
        "local_model_response_content_missing:"
        "ollama_message_keys=content:content_type=str:content_chars=0:"
        "thinking_chars=0:response_chars=-1:tool_calls=-1:done=True:"
        "done_reason=stop:token=must-not-appear"
    )
    assert worker._safe_api_error_detail(error) == ""


def test_safe_api_error_detail_does_not_echo_untrusted_local_model_exception_text():
    error = worker.LocalModelError(
        "local_model_request_TimeoutError token=must-not-appear"
    )
    assert worker._safe_api_error_detail(error) == ""


def test_safe_api_error_detail_preserves_local_model_http_status_code():
    error = worker.LocalModelError("local_model_http_503")
    assert worker._safe_api_error_detail(error) == "local_error=local_model_http_503"



def test_safe_api_error_detail_reports_local_model_error_identifier():
    from core.local_model_client import LocalModelError

    detail = worker._safe_api_error_detail(LocalModelError("local_model_http_404"))

    assert detail == "message=local_model_http_404"


def test_safe_api_error_detail_redacts_secrets_from_local_model_error_text():
    from core.local_model_client import LocalModelError

    detail = worker._safe_api_error_detail(
        LocalModelError(
            "request failed api_key=supersecret\\nBearer gsk-abcdefghijklmnopqrstuvwxyz1234567890"
        )
    )

    assert "api_key=[REDACTED]" in detail
    assert detail.count("[REDACTED]") >= 2
    assert "supersecret" not in detail
    assert "abcdefghijklmnopqrstuvwxyz" not in detail


def test_safe_api_error_detail_reports_provider_metadata_without_secrets():
    class BadRequestError(Exception):
        status_code = 400
        code = "invalid_request"
        param = "max_tokens"
        message = "Invalid request for gsk-abcdefghijklmnopqrstuvwxyz1234567890"

    detail = worker._safe_api_error_detail(BadRequestError("do not expose this"))

    assert detail.startswith("status=400:code=invalid_request:param=max_tokens:")
    assert "Invalid request" in detail
    assert "gsk-" not in detail
    assert "abcdefghijklmnopqrstuvwxyz" not in detail




def test_safe_api_error_detail_exposes_only_known_provider_failure_metadata():
    class BadRequestError(Exception):
        status_code = 400
        body = {
            "error": {
                "code": "json_validate_failed",
                "failed_generation": (
                    "max completion tokens reached before generating a valid document"
                ),
            }
        }

    detail = worker._safe_api_error_detail(BadRequestError("provider rejected request"))

    assert "code=json_validate_failed" in detail
    assert (
        "failed_generation=max completion tokens reached before generating a valid document"
        in detail
    )



def test_safe_api_error_detail_preserves_only_allowlisted_local_model_transient_code():
    from core.local_model_client import LocalModelError

    detail = worker._safe_api_error_detail(
        LocalModelError("local_model_request_TimeoutError")
    )

    assert detail == "local_model_error=local_model_request_TimeoutError"
    assert worker._safe_api_error_detail(
        LocalModelError("sensitive provider response must not be exposed")
    ) == ""


def test_safe_api_error_detail_includes_request_id_and_redacted_generation():
    class FakeResponse:
        headers = {
            "x-request-id": "req_abc123",
            "x-groq-region": "us-east-1",
            "authorization": "Bearer must-not-appear",
        }

    class BadRequestError(Exception):
        status_code = 400
        body = {
            "error": {
                "code": "json_validate_failed",
                "failed_generation": (
                    "invalid output gsk_abcdefghijklmnopqrstuvwxyz1234567890 "
                    "and api_key=supersecret"
                ),
            }
        }
        response = FakeResponse()

    detail = worker._safe_api_error_detail(BadRequestError("provider rejected request"))

    assert "request_id=req_abc123" in detail
    assert "region=us-east-1" in detail
    assert "failed_generation=invalid output [REDACTED] and api_key=[REDACTED]" in detail
    assert "supersecret" not in detail
    assert "must-not-appear" not in detail



def test_append_only_generation_failure_includes_safe_api_error_detail(monkeypatch, tmp_path):
    target = tmp_path / "tests" / "test_sample.py"
    target.parent.mkdir()
    target.write_text("def test_existing():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    # Keep this diagnostic assertion independent of the hosted Groq model env.
    # Pin client metadata explicitly; environment/provider configuration must not leak into this unit test.
    client = FakeClient([])
    client.model = ""
    client.protocol = ""

    class BadRequestError(Exception):
        status_code = 400
        code = "invalid_request"
        param = "max_tokens"
        message = "Requested token budget exceeds limit"

    def fail_ask(*args, **kwargs):
        raise BadRequestError("provider rejected request")

    monkeypatch.setattr(worker, "ask_text", fail_ask)
    plan, error = worker.build_append_only_test_plan(
        client, "Add one boundary regression", "tests/test_sample.py",
        target.read_text(encoding="utf-8"),
    )

    assert plan is None
    assert error.startswith(
        "append_only_test_generation_failed:BadRequestError:"
        "model=unknown:local_protocol=unknown"
    )
    assert "status=400:code=invalid_request:param=max_tokens:" in error
    assert "message=Requested token budget exceeds limit" in error
    assert target.read_text(encoding="utf-8") == "def test_existing():\n    assert True\n"

def test_catalog_exhaustion_fail_closed_task_has_deterministic_plan(monkeypatch, tmp_path):
    from core.line_development_runtime import _deterministic_autonomous_test_plan

    chosen = "tests/test_catalog_exhaustion_analyzer.py"
    target = tmp_path / chosen
    target.parent.mkdir(parents=True)
    anchor = "def test_public_function_discovery_skips_protocol_and_abstract_stubs():"
    target.write_text(anchor + "\n    pass\n", encoding="utf-8")
    monkeypatch.setattr(worker, "ROOT", tmp_path)

    plan, error = _deterministic_autonomous_test_plan(
        chosen, "catalog-exhaustion-analyzer-main-fail-closed-20261105"
    )

    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    change = plan["changes"][0]
    assert change["file"] == chosen
    candidate = target.read_text(encoding="utf-8").replace(change["old"], change["new"], 1)
    compile(candidate, chosen, "exec")
    assert "test_main_fails_closed_on_malformed_recovery_state" in candidate

def test_every_deterministic_task_mapping_has_an_executable_plan():
    from core.line_development_runtime import (
        _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS,
        _deterministic_autonomous_test_plan,
    )

    missing = []
    for task_id, target in _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS.items():
        plan, error = _deterministic_autonomous_test_plan(target, task_id)
        if plan is None and error is None:
            missing.append(task_id)
    assert missing == []


def test_repo_files_preserves_bounded_git_stderr_on_failure(monkeypatch):
    def failed_git(command):
        assert command == ["git", "ls-files"]
        return subprocess.CompletedProcess(
            command, 128, "", "fatal: index file corrupt"
        )

    monkeypatch.setattr(worker, "run", failed_git)

    try:
        worker.repo_files()
    except RuntimeError as exc:
        assert str(exc) == (
            "git ls-files failed (exit=128): fatal: index file corrupt"
        )
    else:
        raise AssertionError("repo_files should fail closed")


def test_repo_files_enforces_exact_autonomous_allowed_path_manifest(monkeypatch):
    import pytest

    tracked = "\n".join(
        [
            "tests/test_allowed.py",
            "tests/test_neighbor.py",
            "README.md",
            ".github/workflows/secret.yml",
            "scripts/worker.py",
        ]
    )

    def fake_run(command, **_kwargs):
        assert command == ["git", "ls-files"]
        return subprocess.CompletedProcess(command, 0, stdout=tracked, stderr="")

    monkeypatch.setattr(worker, "run", fake_run)
    monkeypatch.setattr(worker, "_is_shared_policy_autonomous", lambda _path: True)

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/test_allowed.py"]')
    assert worker.repo_files() == ["tests/test_allowed.py"]

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["tests/not-tracked.py"]')
    with pytest.raises(RuntimeError, match="references untracked files"):
        worker.repo_files()

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '[".github/workflows/secret.yml"]')
    with pytest.raises(RuntimeError, match="contains a protected file"):
        worker.repo_files()

    monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", '["../tests/test_allowed.py"]')
    with pytest.raises(RuntimeError, match="AUTONOMOUS_ALLOWED_PATHS is invalid"):
        worker.repo_files()



def test_groq_completions_adapter_drops_only_local_reasoning_option():
    captured = {}
    expected_response = object()

    class CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return expected_response

    client = type(
        "Client",
        (),
        {"chat": type("Chat", (), {"completions": CaptureCompletions()})()},
    )()

    adapter = worker._GroqCompletionsAdapter(client)
    response = adapter.create(
        model="openai/gpt-oss-20b",
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.0,
        include_reasoning=False,
    )

    assert response is expected_response
    assert captured == {
        "model": "openai/gpt-oss-20b",
        "messages": [{"role": "user", "content": "hello"}],
        "temperature": 0.0,
    }



def test_mac_local_ollama_selects_only_allowlisted_lfm3(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")

    client = worker.create_model_client_from_env()

    assert client.model == "lfm3:1.7b-qad-q4_0"
    assert client.protocol == "ollama"
    assert client.base_url == "http://127.0.0.1:11434"


def test_mac_local_ollama_rejects_unapproved_model_and_nonlocal_source(monkeypatch):
    import pytest
    from core.local_model_client import LocalModelError

    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "mac-local")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "unapproved-model")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    with pytest.raises(LocalModelError, match="configuration_not_allowed"):
        worker.create_model_client_from_env()

    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "github-actions")
    with pytest.raises(Exception, match="model_provider_not_configured"):
        worker.create_model_client_from_env()

def test_distributed_loop_ollama_uses_only_allowlisted_local_lfm3(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")

    client = worker.create_model_client_from_env()

    assert client.model == "lfm3:1.7b-qad-q4_0"
    assert client.protocol == "ollama"
    assert client.base_url == "http://127.0.0.1:11434"


def test_ask_text_retries_only_empty_ollama_completion_at_low_temperature(monkeypatch):
    from core.local_model_client import LocalModelError

    monkeypatch.delenv("DEV_AI_REASONING_EFFORT", raising=False)
    attempts = []

    class RetryCompletions:
        def create(self, **kwargs):
            attempts.append(kwargs.copy())
            if len(attempts) == 1:
                raise LocalModelError(
                    "local_model_response_content_missing:ollama_message_keys=content,role"
                )
            return _Response("def test_boundary():\n    assert True\n")

    client = type(
        "Client",
        (),
        {
            "model": "lfm3:1.7b-qad-q4_0",
            "protocol": "ollama",
            "chat": type("Chat", (), {"completions": RetryCompletions()})(),
        },
    )()

    result = worker.ask_text(client, "system", "prompt", max_tokens=700)

    assert result == "def test_boundary():\n    assert True\n"
    assert len(attempts) == 2
    assert attempts[0]["temperature"] == 0.0
    assert attempts[1]["temperature"] == 0.2
    assert attempts[0]["messages"] == attempts[1]["messages"]
    assert attempts[0]["max_completion_tokens"] == attempts[1]["max_completion_tokens"] == 700
    assert attempts[0]["include_reasoning"] is attempts[1]["include_reasoning"] is False


def test_ask_text_directly_requests_bounded_plain_text(monkeypatch):
    monkeypatch.setenv("DEV_AI_REASONING_EFFORT", "medium")
    captured = {}

    class CaptureCompletions:
        def create(self, **kwargs):
            captured.update(kwargs)
            return _Response("plain text result")

    client = type(
        "Client",
        (),
        {
            "model": "fixture-model",
            "chat": type("Chat", (), {"completions": CaptureCompletions()})(),
        },
    )()

    result = worker.ask_text(client, "system instruction", "user prompt", max_tokens=123)

    assert result == "plain text result"
    assert captured == {
        "model": "fixture-model",
        "messages": [
            {"role": "system", "content": "system instruction"},
            {"role": "user", "content": "user prompt"},
        ],
        "temperature": 0.0,
        "max_completion_tokens": 123,
        "reasoning_effort": "medium",
        "include_reasoning": False,
    }



def test_distributed_loop_ollama_applies_configured_local_model_timeout(monkeypatch):
    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("RSI_LOCAL_MODEL_TIMEOUT", "120")

    client = worker.create_model_client_from_env()

    assert client.timeout == 120.0


def test_distributed_loop_ollama_rejects_invalid_configured_timeout(monkeypatch):
    import pytest
    from core.local_model_client import LocalModelError

    monkeypatch.setenv("RSI_MODEL_PROVIDER", "ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("RSI_LOCAL_MODEL_TIMEOUT", "241")

    with pytest.raises(LocalModelError, match="timeout_invalid"):
        worker.create_model_client_from_env()



def test_distributed_loop_opencode_uses_only_verified_local_lfm3(monkeypatch):
    from core.opencode_local_model_client import OpenCodeLocalModelClient

    monkeypatch.setenv("RSI_MODEL_PROVIDER", "opencode-ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("RSI_LOCAL_MODEL_TIMEOUT", "120")
    monkeypatch.setenv("OPENCODE_LOCAL_INFERENCE_VERIFIED", "true")

    client = worker.create_model_client_from_env()

    assert isinstance(client, OpenCodeLocalModelClient)
    assert client.model == "lfm3:1.7b-qad-q4_0"
    assert client.protocol == "opencode-ollama"
    assert client.base_url == "http://127.0.0.1:11434"


def test_distributed_loop_opencode_rejects_unverified_or_remote_lane(monkeypatch):
    import pytest
    from core.local_model_client import LocalModelError

    monkeypatch.setenv("RSI_MODEL_PROVIDER", "opencode-ollama")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:11434")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "lfm3:1.7b-qad-q4_0")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "ollama")
    monkeypatch.setenv("OPENCODE_LOCAL_INFERENCE_VERIFIED", "false")
    with pytest.raises(LocalModelError, match="inference_not_verified"):
        worker.create_model_client_from_env()

    monkeypatch.setenv("OPENCODE_LOCAL_INFERENCE_VERIFIED", "true")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://example.com:11434")
    with pytest.raises(LocalModelError, match="configuration_not_allowed"):
        worker.create_model_client_from_env()


def test_unwraps_only_single_complete_python_fence_with_test_function():
    source = "def test_generated_boundary():\n    assert True"
    assert worker._unwrap_single_test_code_fence(
        "```python\n" + source + "\n```"
    ) == source
    assert worker._unwrap_single_test_code_fence(
        "```\n" + source + "\n```"
    ) == source
    commented = "# harmless note\n" + source
    assert worker._unwrap_single_test_code_fence(
        "```python\n" + commented + "\n```"
    ) == commented
    invalid_fenced_pass = "```python\npass\n```"
    assert worker._unwrap_single_test_code_fence(invalid_fenced_pass) == invalid_fenced_pass


def test_does_not_unwrap_fenced_prose_or_multiple_or_incomplete_fences():
    source = "def test_generated_boundary():\n    assert True"
    invalid = [
        "Explanation\n```python\n" + source + "\n```",
        "```python\n" + source + "\n```\n```python\n" + source + "\n```",
        "```python\n" + source,
        "```python\nimport os\n" + source + "\n```",
    ]
    for response in invalid:
        assert worker._unwrap_single_test_code_fence(response) == response


def test_distributed_loop_litert_uses_only_verified_local_gemma(monkeypatch):
    import pytest
    from core.local_model_client import LocalModelClient, LocalModelError

    monkeypatch.delenv("RSI_MODEL_PROVIDER", raising=False)
    monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
    monkeypatch.setenv("AUTONOMOUS_RUN_SOURCE", "distributed-loop")
    monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4-e2b")
    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
    monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")
    monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "true")
    monkeypatch.setenv("FREE_ONLY_BILLING_GUARD_CONFIRMED", "true")

    client = worker.create_model_client_from_env()

    assert isinstance(client, LocalModelClient)
    assert client.model == "gemma4-e2b"
    assert client.protocol == "openai-compatible"
    assert client.base_url == "http://127.0.0.1:9379/v1"

    monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://example.com:9379/v1")
    with pytest.raises(LocalModelError, match="litert_local_model_configuration_not_allowed"):
        worker.create_model_client_from_env()


def test_agent_events_empty_payload_task_has_exact_deterministic_plan():
    from core.line_development_runtime import (
        _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS,
        _deterministic_autonomous_test_plan,
    )

    task_id = "agent-events-empty-payload-immutable-20261230-r1"
    target = "tests/test_agent_events.py"
    assert _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[task_id] == target

    plan, error = _deterministic_autonomous_test_plan(target, task_id)
    assert error is None
    assert plan is not None
    assert plan["source"] == "deterministic_autonomous_task"
    assert plan["no_change"] is False
    assert plan["changes"][0]["file"] == target
    change = plan["changes"][0]
    source = (worker.ROOT / target).read_text(encoding="utf-8")
    assert source.endswith(change["old"])
    candidate = source.replace(change["old"], change["new"], 1)
    assert candidate.startswith(source)
    assert candidate.count("def test_event_without_payload_uses_empty_immutable_mapping(") == 1

    wrong_target, wrong_error = _deterministic_autonomous_test_plan(
        "tests/test_agent_events.py.bak", task_id
    )
    assert wrong_target is None
    assert wrong_error == "deterministic_target_mismatch"


def test_agent_events_empty_payload_r2_has_exact_append_only_plan():
    from core.line_development_runtime import (
        _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS,
        _deterministic_autonomous_test_plan,
    )

    task_id = "agent-events-empty-payload-immutable-20261230-r2"
    target = "tests/test_agent_events.py"
    name = "test_event_none_payload_is_normalized_to_immutable_empty_mapping"
    assert _DETERMINISTIC_AUTONOMOUS_TASK_TARGETS[task_id] == target

    plan, error = _deterministic_autonomous_test_plan(target, task_id)
    assert error is None and plan is not None
    source = (worker.ROOT / target).read_text(encoding="utf-8")
    expected_addition = (
        "\n"
        f"def {name}() -> None:\n"
        "    event = AgentEvent(\n"
        '        event_id="evt-empty-payload",\n'
        '        task_id="task-empty-payload",\n'
        '        agent_id="creator",\n'
        '        role="idea",\n'
        '        event_type="proposal_created",\n'
        '        status="COMPLETED",\n'
        "        payload=None,\n"
        "    )\n"
        "    assert dict(event.payload) == {}\n"
        "    with pytest.raises(TypeError):\n"
        '        event.payload["count"] = 1\n'
    )
    if f"def {name}(" in source:
        assert plan == {"no_change": True, "source": "deterministic_autonomous_task"}
        assert source.endswith(expected_addition)
    else:
        assert plan["no_change"] is False
        change = plan["changes"][0]
        assert source.endswith(change["old"])
        assert change["new"] == change["old"] + expected_addition
        candidate = source.replace(change["old"], change["new"], 1)
        assert candidate.startswith(source)
        assert candidate.endswith(expected_addition)
        assert candidate.count(f"def {name}(") == 1

    assert _deterministic_autonomous_test_plan("tests/test_agent_events.py.bak", task_id)[1] == "deterministic_target_mismatch"
def test_build_plan_adds_rea_pass_few_shot_context_when_available(monkeypatch):
    captured = {}
    monkeypatch.setenv("REA_RAG_DB_PATH", "/tmp/rea-rag.sqlite3")
    monkeypatch.setenv("AUTONOMOUS_TASK_ID", "next-task")
    monkeypatch.setattr(
        "scripts.rea_rag.build_successful_few_shot_context",
        lambda *args, **kwargs: "REA PASS example: prior safe pattern",
        raising=False,
    )
    monkeypatch.setattr(worker, "ask", lambda client, system, prompt, max_tokens=0: captured.setdefault("prompt", prompt) or "{}")
    monkeypatch.setattr(worker, "parse_plan", lambda value: {"no_change": True})
    worker.build_plan(object(), "Add a guard", "scripts/sample.py", "current source")
    assert "REA PASS example: prior safe pattern" in captured["prompt"]

import ast
import pytest
from scripts.mini_loop_experiment import MiniLoopError, validate_append, load_state, save_state, STATE_SCHEMA

ORIGINAL = "def test_existing():\n    assert len('loop') == 4\n"

def test_accepts_one_additive_test_function():
    result = validate_append(ORIGINAL, "def test_new_boundary():\n    assert 1 + 1 == 2")
    tree = ast.parse(result)
    assert [node.name for node in tree.body if isinstance(node, ast.FunctionDef)] == [
        "test_existing", "test_new_boundary"
    ]

@pytest.mark.parametrize("generated", [
    "", "def test_new():\n    pass\n\ndef helper():\n    pass",
    "import os\ndef test_new():\n    pass", "def test_new():\n    open('x')",
    "def test_new(value):\n    assert value", "def test_existing():\n    assert False",
    "def test_new(:\n    pass",
])
def test_rejects_invalid_or_unsafe_generated_source(generated):
    with pytest.raises(MiniLoopError):
        validate_append(ORIGINAL, generated)

def test_rejects_assertion_that_does_not_call_target_behavior():
    target_source = "def calculate_progress(queue):\n    return len(queue)\n"
    target_original = "from scripts.free_deterministic_loop import calculate_progress\n" + ORIGINAL
    with pytest.raises(MiniLoopError, match="target_behavior_assertion_required"):
        validate_append(
            target_original,
            "def test_trivial():\n    assert len('') == 0",
            target_source,
        )


def test_requires_target_call_inside_assertion():
    target_source = "def calculate_progress(queue):\n    return len(queue)\n"
    target_original = "from scripts.free_deterministic_loop import calculate_progress\n" + ORIGINAL
    candidate = (
        "def test_empty_queue_progress():\n"
        "    result = calculate_progress([])\n"
        "    assert result == 0"
    )
    result = validate_append(target_original, candidate, target_source)
    assert "test_empty_queue_progress" in result


def test_rejects_vacuous_or_missing_assertions():
    with pytest.raises(MiniLoopError, match="vacuous_assertion_rejected"):
        validate_append(ORIGINAL, "def test_vacuous():\n    assert True")
    with pytest.raises(MiniLoopError, match="test_assertion_required"):
        validate_append(ORIGINAL, "def test_empty():\n    pass")


def test_accepts_one_outer_python_markdown_fence():
    fenced = chr(96) * 3 + "python\ndef test_fenced_boundary():\n    assert len('loop') == 4\n" + chr(96) * 3
    result = validate_append(ORIGINAL, fenced)
    tree = ast.parse(result)
    assert tree.body[-1].name == "test_fenced_boundary"


@pytest.mark.parametrize("generated", [
    "prose\n" + chr(96) * 3 + "python\ndef test_x():\n    assert True\n" + chr(96) * 3,
    chr(96) * 3 + "python\ndef test_x():\n    assert True\n",
    chr(96) * 3 + "python\ndef test_x():\n    assert True\n" + chr(96) * 3 + "\nextra",
    chr(96) * 3 + "python\ndef test_x():\n    " + chr(96) * 3 + "inner\n" + chr(96) * 3,
])
def test_rejects_malformed_or_embedded_markdown_fences(generated):
    with pytest.raises(MiniLoopError, match="markdown_or_whitespace_rejected"):
        validate_append(ORIGINAL, generated)


def test_rejects_oversized_generated_source():
    with pytest.raises(MiniLoopError, match="generated_size_invalid"):
        validate_append(ORIGINAL, "def test_new():\n    " + "pass " * 400)

def test_generated_test_is_only_a_candidate_and_never_runs():
    import inspect
    from scripts import mini_loop_experiment
    source = inspect.getsource(mini_loop_experiment.run)
    assert "subprocess.run" not in source
    assert "DISABLED_STATIC_ONLY" in source
    assert "VALIDATED_NOT_EXECUTED" in source


def test_persistent_state_round_trip_and_bounded_history(tmp_path):
    path = tmp_path / "state.json"
    state = {"schema": STATE_SCHEMA, "cycle": 2,
             "history": [{"cycle": 1}, {"cycle": 2}]}
    save_state(path, state)
    restored = load_state(path)
    assert restored["cycle"] == 2
    assert restored["history"] == state["history"]
    assert restored["recovery"] == "restored"


def test_corrupt_persistent_state_fails_closed_to_empty_state(tmp_path):
    path = tmp_path / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"schema":"mini-loop-persistent-state-v1","cycle":99,"history":[],"sha256":"bad"}')
    restored = load_state(path)
    assert restored["cycle"] == 0
    assert restored["history"] == []
    assert restored["recovery"] == "state_integrity_mismatch"


def test_oversized_persistent_state_is_rejected(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("x" * 20_000)
    restored = load_state(path)
    assert restored["cycle"] == 0
    assert restored["recovery"] == "state_too_large"


def test_generate_test_retries_empty_response_with_short_prompt(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini
    responses = [
        {"message": {"content": "", "thinking": ""}, "done": True, "done_reason": "stop", "eval_count": 0},
        {"message": {"content": "def test_retry():\n    assert len('loop') == 4", "thinking": ""},
         "done": True, "done_reason": "stop", "eval_count": 6, "prompt_eval_count": 20,
         "total_duration": 123, "load_duration": 45},
    ]
    requests = []
    class FakeResponse:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.value).encode()
    def fake_urlopen(request, timeout):
        requests.append(request)
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr(mini.urllib.request, "urlopen", fake_urlopen)
    diagnostics = {}
    generated = mini.generate_test("add a boundary test", "source" * 1000,
                                   ORIGINAL, response_metadata=diagnostics)
    assert generated == "def test_retry():\n    assert len('loop') == 4"
    assert len(requests) == 2
    request_payloads = [json.loads(request.data.decode()) for request in requests]
    assert all(item["think"] is False for item in request_payloads)
    assert [item["options"]["num_predict"] for item in request_payloads] == [512, 1024]
    assert all(request.full_url.endswith("/api/chat") for request in requests)
    assert all(item["messages"][0]["role"] == "user" for item in request_payloads)
    assert len(requests[1].data) < len(requests[0].data)
    assert diagnostics["attempt_count"] == 2
    assert diagnostics["attempts"][0]["response_chars"] == 0
    assert diagnostics["attempts"][1]["eval_count"] == 6
    mini.validate_append(ORIGINAL, generated)


def test_generate_test_reports_empty_after_bounded_retry(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini
    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps({"message": {"content": "", "thinking": ""},
                                           "done": True, "done_reason": "stop"}).encode()
    monkeypatch.setattr(mini.urllib.request, "urlopen", lambda *args, **kwargs: FakeResponse())
    diagnostics = {}
    with pytest.raises(MiniLoopError, match="model_response_empty"):
        mini.generate_test("task", "source", ORIGINAL, response_metadata=diagnostics)
    assert diagnostics["attempt_count"] == 2
    assert diagnostics["final_response_chars"] == 0


@pytest.mark.parametrize("message", [
    {"content": "def test_thinking_missing():\n    assert len('loop') == 4"},
    {"content": "def test_thinking_null():\n    assert len('loop') == 4", "thinking": None},
])
def test_generate_test_accepts_missing_or_null_thinking(monkeypatch, message):
    import json
    from scripts import mini_loop_experiment as mini

    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self):
            return json.dumps({"message": message, "done": True,
                               "done_reason": "stop", "eval_count": 8}).encode()

    monkeypatch.setattr(mini.urllib.request, "urlopen",
                        lambda *args, **kwargs: FakeResponse())
    diagnostics = {}
    generated = mini.generate_test("task", "source", ORIGINAL,
                                   response_metadata=diagnostics)
    assert generated.startswith("def test_thinking_")
    mini.validate_append(ORIGINAL, generated)
    assert diagnostics["attempts"][0]["thinking_chars"] == 0


def test_generate_test_retries_length_truncation_with_larger_budget(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini
    responses = [
        {"message": {"content": ""}, "done": True,
         "done_reason": "length", "eval_count": 512},
        {"message": {"content": "def test_after_budget_retry():\n    assert len('loop') == 4"},
         "done": True, "done_reason": "stop", "eval_count": 17},
    ]
    payloads = []

    class FakeResponse:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.value).encode()

    def fake_urlopen(request, timeout):
        payloads.append(json.loads(request.data.decode()))
        return FakeResponse(responses.pop(0))

    monkeypatch.setattr(mini.urllib.request, "urlopen", fake_urlopen)
    generated = mini.generate_test("task", "source", ORIGINAL)
    assert generated == "def test_after_budget_retry():\n    assert len('loop') == 4"
    assert [p["options"]["num_predict"] for p in payloads] == [512, 1024]


def test_generate_test_discards_nonempty_truncated_response_and_retries(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini
    responses = [
        {"message": {"content": "def test_partial():\n    assert len('x') == 1"},
         "done": True, "done_reason": "length", "eval_count": 512},
        {"message": {"content": "def test_complete():\n    assert len('loop') == 4"},
         "done": True, "done_reason": "stop", "eval_count": 20},
    ]
    class FakeResponse:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.value).encode()
    def fake_urlopen(*args, **kwargs):
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr(mini.urllib.request, "urlopen", fake_urlopen)
    diagnostics = {}
    generated = mini.generate_test("task", "source", ORIGINAL,
                                   response_metadata=diagnostics)
    assert generated == "def test_complete():\n    assert len('loop') == 4"
    assert diagnostics["attempts"][0]["response_chars"] > 0
    assert diagnostics["attempts"][0]["done_reason"] == "length"
    mini.validate_append(ORIGINAL, generated)


def test_generate_test_rejects_truncated_response_after_retry(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini
    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self):
            return json.dumps({"message": {"content": "def test_partial():\n    assert len('x') == 1"},
                               "done": True, "done_reason": "length",
                               "eval_count": 512}).encode()
    monkeypatch.setattr(mini.urllib.request, "urlopen",
                        lambda *args, **kwargs: FakeResponse())
    diagnostics = {}
    with pytest.raises(MiniLoopError, match="model_response_truncated"):
        mini.generate_test("task", "source", ORIGINAL,
                           response_metadata=diagnostics)
    assert diagnostics["attempt_count"] == 2
    assert diagnostics["failure_reason"] == "model_response_truncated"


def test_rejects_undefined_tmp_path_name_before_execution():
    with pytest.raises(MiniLoopError, match="undefined_name:tmp_path"):
        validate_append(
            ORIGINAL,
            "def test_undefined_fixture():\n    result = tmp_path / \"result.json\"\n    assert result.name == \"result.json\"",
        )


def test_rejects_with_statement_with_specific_ast_diagnostic():
    with pytest.raises(MiniLoopError, match="unsafe_ast_node:With"):
        validate_append(
            ORIGINAL,
            "def test_with_block():\n    with open('unused') as handle:\n        assert handle"
        )


def test_run_retries_once_after_unsafe_ast_rejection(tmp_path, monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts" / "free_deterministic_loop.py").write_text("def calculate_progress(queue):\n    return len(queue)\n")
    target_original = "from scripts.free_deterministic_loop import calculate_progress\n" + ORIGINAL
    (tmp_path / "tests" / "test_free_deterministic_loop.py").write_text(target_original)
    monkeypatch.setattr(mini, "ROOT", tmp_path)
    evidence_path = tmp_path / "evidence.json"
    state_path = tmp_path / "state.json"
    monkeypatch.setenv("MINI_LOOP_TASK", "add one boundary test")
    monkeypatch.setenv("MINI_LOOP_EVIDENCE", str(evidence_path))
    monkeypatch.setenv("MINI_LOOP_STATE", str(state_path))

    responses = iter([
        "def test_first_draft():\n    with pytest.raises(ValueError):\n        int('x')\n    assert calculate_progress([]) == 0",
        "def test_retry_draft():\n    assert calculate_progress([]) == 0",
    ])
    calls = []
    def fake_generate(task, source, existing, history, metadata):
        calls.append(task)
        return next(responses)
    monkeypatch.setattr(mini, "generate_test", fake_generate)

    assert mini.run() == 0
    result = json.loads(evidence_path.read_text())
    assert len(calls) == 2
    assert "unsafe_ast_node:With" in calls[1]
    assert result["validation"] == "passed"
    assert result["status"] == "VALIDATED_NOT_EXECUTED"
    assert result["generation_diagnostics"]["validation_retry"]["trigger"] == "unsafe_ast_node:With"




def test_run_retries_once_after_multiple_top_level_functions(tmp_path, monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts" / "free_deterministic_loop.py").write_text("def calculate_progress(queue):\n    return len(queue)\n")
    target_original = "from scripts.free_deterministic_loop import calculate_progress\n" + ORIGINAL
    (tmp_path / "tests" / "test_free_deterministic_loop.py").write_text(target_original)
    monkeypatch.setattr(mini, "ROOT", tmp_path)
    evidence_path = tmp_path / "evidence.json"
    state_path = tmp_path / "state.json"
    monkeypatch.setenv("MINI_LOOP_TASK", "add one boundary test")
    monkeypatch.setenv("MINI_LOOP_EVIDENCE", str(evidence_path))
    monkeypatch.setenv("MINI_LOOP_STATE", str(state_path))

    responses = iter([
        "def test_first_draft():\n    assert calculate_progress([]) == 0\n\ndef helper():\n    return 2",
        "def test_retry_draft():\n    assert calculate_progress([]) == 0",
    ])
    calls = []
    def fake_generate(task, source, existing, history, metadata):
        calls.append(task)
        return next(responses)
    monkeypatch.setattr(mini, "generate_test", fake_generate)

    assert mini.run() == 0
    result = json.loads(evidence_path.read_text())
    assert len(calls) == 2
    assert "exactly_one_function_required" in calls[1]
    assert result["validation"] == "passed"
    assert result["status"] == "VALIDATED_NOT_EXECUTED"
    assert result["generation_diagnostics"]["validation_retry"]["trigger"] == "exactly_one_function_required"



def test_run_retries_twice_after_repeated_syntax_errors(tmp_path, monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini

    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts" / "free_deterministic_loop.py").write_text(
        "def calculate_progress(queue):\n    return len(queue)\n"
    )
    target_original = "from scripts.free_deterministic_loop import calculate_progress\n" + ORIGINAL
    (tmp_path / "tests" / "test_free_deterministic_loop.py").write_text(target_original)
    monkeypatch.setattr(mini, "ROOT", tmp_path)
    evidence_path = tmp_path / "evidence.json"
    state_path = tmp_path / "state.json"
    monkeypatch.setenv("MINI_LOOP_TASK", "add one boundary test")
    monkeypatch.setenv("MINI_LOOP_EVIDENCE", str(evidence_path))
    monkeypatch.setenv("MINI_LOOP_STATE", str(state_path))

    responses = iter([
        "def test_broken(:\n    assert calculate_progress([]) == 0",
        "def test_still_broken(:\n    assert calculate_progress([]) == 0",
        "def test_recovered():\n    assert calculate_progress([]) == 0",
    ])
    calls = []
    def fake_generate(task, source, existing, history, metadata):
        calls.append(task)
        return next(responses)
    monkeypatch.setattr(mini, "generate_test", fake_generate)

    assert mini.run() == 0
    result = json.loads(evidence_path.read_text())
    assert len(calls) == 3
    assert "python_syntax_invalid" in calls[1]
    assert "python_syntax_invalid" in calls[2]
    assert result["validation"] == "passed"
    assert result["status"] == "VALIDATED_NOT_EXECUTED"
    retries = result["generation_diagnostics"]["validation_retries"]
    assert len(retries) == 2
    assert all("python_syntax_invalid" in item["trigger"] for item in retries)



def test_docker_sandbox_executes_in_real_container_when_available():
    import shutil
    import subprocess
    from scripts import mini_loop_experiment as mini
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker CLI unavailable")
    try:
        ready = subprocess.run(
            [docker, "info"], text=True, capture_output=True, timeout=5, check=False
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ready = False
    if not ready:
        pytest.skip("Docker daemon unavailable")
    result = mini.run_in_docker_sandbox(
        "VALUE = 1\n",
        "def test_sandbox_fixture():\n    assert 1 + 1 == 2\n",
    )
    assert result["status"] == "PASS", result


def test_docker_sandbox_fails_closed_when_docker_is_unavailable(monkeypatch):
    from scripts import mini_loop_experiment as mini
    monkeypatch.setattr(mini.shutil, "which", lambda name: None)
    result = mini.run_in_docker_sandbox("VALUE = 1\n", "def test_candidate():\n    assert 1 == 1\n")
    assert result["status"] == "BLOCKED"
    assert result["failure_reason"] == "docker_unavailable"


def test_docker_sandbox_uses_networkless_read_only_resource_limited_container(monkeypatch):
    from pathlib import Path
    from scripts import mini_loop_experiment as mini
    calls = []
    monkeypatch.setattr(mini.shutil, "which", lambda name: "/usr/bin/docker")

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        if command[1] == "build":
            dockerfile = Path(command[-1]) / "Dockerfile"
            assert dockerfile.read_text() == mini.SANDBOX_DOCKERFILE
        else:
            assert command[1] == "run"
            mount = next(item for item in command if item.startswith("type=bind,"))
            workspace = Path(mount.split("source=", 1)[1].split(",target=", 1)[0])
            assert (workspace / mini.SOURCE).read_text() == "VALUE = 1\n"
            assert (workspace / mini.TARGET).read_text().startswith("def test_candidate")
        return mini.subprocess.CompletedProcess(command, 0, "1 passed", "")

    monkeypatch.setattr(mini.subprocess, "run", fake_run)
    result = mini.run_in_docker_sandbox(
        "VALUE = 1\n", "def test_candidate():\n    assert 1 == 1\n"
    )
    assert result["status"] == "PASS"
    assert len(calls) == 2
    command = calls[1][0]
    for required in (
        "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true", "--pids-limit", "64",
        "--memory", "256m", "--memory-swap", "256m", "--cpus", "1",
        "--user", "65534:65534", "--tmpfs",
    ):
        assert required in command
    assert any(item.endswith(",readonly") for item in command if item.startswith("type=bind,"))
    assert calls[1][1]["timeout"] == mini.SANDBOX_RUN_TIMEOUT_SECONDS


def test_docker_sandbox_does_not_run_tests_when_image_build_fails(monkeypatch):
    from scripts import mini_loop_experiment as mini
    calls = []
    monkeypatch.setattr(mini.shutil, "which", lambda name: "/usr/bin/docker")
    def fake_run(command, **kwargs):
        calls.append(command)
        return mini.subprocess.CompletedProcess(command, 1, "", "build failed")
    monkeypatch.setattr(mini.subprocess, "run", fake_run)
    result = mini.run_in_docker_sandbox("VALUE = 1\n", "def test_candidate():\n    assert 1 == 1\n")
    assert result["status"] == "BLOCKED"
    assert result["failure_reason"] == "sandbox_image_build_failed"
    assert len(calls) == 1


def test_selected_model_uses_configured_local_ollama_model(monkeypatch):
    from scripts import mini_loop_experiment as mini
    monkeypatch.setenv("MINI_LOOP_MODEL", "qwen3:14b")
    assert mini.selected_model() == "qwen3:14b"


def test_selected_model_preserves_lfm3_default_when_unset_or_blank(monkeypatch):
    from scripts import mini_loop_experiment as mini
    monkeypatch.delenv("MINI_LOOP_MODEL", raising=False)
    assert mini.selected_model() == "lfm3:1.7b-qad-q4_0"
    monkeypatch.setenv("MINI_LOOP_MODEL", "   ")
    assert mini.selected_model() == "lfm3:1.7b-qad-q4_0"


def test_generate_test_requests_bounded_json_schema_output(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini

    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self):
            return json.dumps({
                "message": {"content": json.dumps({
                    "test_source": "def test_structured_output():\n    assert len('loop') == 4"
                })},
                "done": True, "done_reason": "stop", "eval_count": 24,
            }).encode()

    captured = {}
    def fake_urlopen(request, timeout):
        captured.update(json.loads(request.data.decode()))
        return FakeResponse()

    monkeypatch.setattr(mini.urllib.request, "urlopen", fake_urlopen)
    generated = mini.generate_test("task", "source", ORIGINAL)
    assert generated.startswith("def test_structured_output")
    assert captured["format"]["type"] == "object"
    assert captured["format"]["required"] == ["test_source"]
    mini.validate_append(ORIGINAL, generated)


def test_generate_test_retries_malformed_json_response_and_records_diagnostics(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini
    responses = [
        {"message": {"content": "{"}, "done": True, "done_reason": "stop", "eval_count": 2},
        {"message": {"content": json.dumps({
            "test_source": "def test_json_retry():\\n    assert len('loop') == 4"
        })}, "done": True, "done_reason": "stop", "eval_count": 18},
    ]
    class FakeResponse:
        def __init__(self, value): self.value = value
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self): return json.dumps(self.value).encode()
    payloads = []
    def fake_urlopen(request, timeout):
        payloads.append(json.loads(request.data.decode()))
        return FakeResponse(responses.pop(0))
    monkeypatch.setattr(mini.urllib.request, "urlopen", fake_urlopen)
    diagnostics = {}
    generated = mini.generate_test("task", "source", ORIGINAL, response_metadata=diagnostics)
    assert generated == "def test_json_retry():\\n    assert len('loop') == 4"
    assert len(payloads) == 2
    assert diagnostics["attempt_count"] == 2
    assert diagnostics["attempts"][0]["failure_reason"] == "model_response_format_invalid"
    assert diagnostics["attempts"][0]["response_chars"] == 1
    assert diagnostics["attempts"][1]["parsed_response_chars"] > 0


def test_generate_test_reports_malformed_json_after_bounded_retry(monkeypatch):
    import json
    from scripts import mini_loop_experiment as mini
    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def read(self):
            return json.dumps({"message": {"content": "{"}, "done": True,
                               "done_reason": "stop"}).encode()
    monkeypatch.setattr(mini.urllib.request, "urlopen",
                        lambda *args, **kwargs: FakeResponse())
    diagnostics = {}
    with pytest.raises(MiniLoopError, match="model_response_format_invalid"):
        mini.generate_test("task", "source", ORIGINAL, response_metadata=diagnostics)
    assert diagnostics["attempt_count"] == 2
    assert diagnostics["failure_reason"] == "model_response_format_invalid"
    assert len(diagnostics["attempts"]) == 2


def test_build_fixed_test_wraps_expression_with_host_owned_assert():
    from scripts.mini_loop_experiment import build_fixed_test
    from scripts.free_deterministic_loop import ast_test_signatures
    import scripts.mini_loop_experiment as mini

    original = (
        "import scripts.free_deterministic_loop as runner\\n"
        + ORIGINAL
    )
    source = "def ast_test_signatures(source, path):\\n    return []\\n"
    expression = 'runner.ast_test_signatures("", "fixture.py") == []'
    generated = build_fixed_test(expression, original)
    assert generated.startswith("def test_mini_loop_boundary_")
    assert "    assert " + expression in generated
    candidate = validate_append(original, generated, source)
    assert "assert " + expression in candidate


@pytest.mark.parametrize("expression", [
    "True",
    "open('unsafe') == None",
    "[x for x in ()] == []",
    "runner.ast_test_signatures('', 'fixture.py')",
    "runner.__dict__ == {}",
])
def test_build_fixed_test_rejects_non_boolean_or_unsafe_expression(expression):
    from scripts.mini_loop_experiment import build_fixed_test
    with pytest.raises(MiniLoopError):
        build_fixed_test(expression, ORIGINAL)

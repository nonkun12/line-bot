import ast
import pytest
from scripts.mini_loop_experiment import MiniLoopError, validate_append, load_state, save_state, STATE_SCHEMA

ORIGINAL = "def test_existing():\n    assert True\n"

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

def test_rejects_markdown_fences():
    with pytest.raises(MiniLoopError, match="markdown_or_whitespace_rejected"):
        validate_append(ORIGINAL, chr(96) * 3 + "python\ndef test_x():\n    pass\n" + chr(96) * 3)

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

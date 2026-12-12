#!/usr/bin/env python3
"""Isolated one-task Mini LOOP: generate, validate, test, and retain evidence only."""
from __future__ import annotations
import ast, json, os, shutil, subprocess, sys, tempfile, time, urllib.request
from datetime import datetime, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
MODEL = "lfm3:1.7b-qad-q4_0"
TARGET = "tests/test_free_deterministic_loop.py"
SOURCE = "scripts/free_deterministic_loop.py"
MAX_GENERATED_CHARS = 1200
MAX_SECONDS = 180

class MiniLoopError(RuntimeError):
    pass

def generate_test(task: str, source: str, existing_tests: str) -> str:
    prompt = """Write exactly ONE new pytest test function for this task.
Return Python source only. No markdown fences, imports, decorators, helper functions,
classes, or module-level statements. Function name must start with test_.
Use only names/imports/fixtures already available in the existing test file.
Do not access network, environment, files, processes, secrets, or OS.
Keep it deterministic and under 1200 characters.
TASK:
""" + task + "\nIMPLEMENTATION (read-only):\n" + source[:9000] + "\nEXISTING TEST FILE:\n" + existing_tests[:9000]
    payload = json.dumps({"model": MODEL, "prompt": prompt, "stream": False,
                          "options": {"temperature": 0, "num_predict": 500}}).encode()
    request = urllib.request.Request(os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/") + "/api/generate",
        data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=MAX_SECONDS) as response:
        result = json.loads(response.read().decode("utf-8"))
    generated = result.get("response", "")
    if not isinstance(generated, str):
        raise MiniLoopError("model_response_invalid")
    return generated.strip()

def validate_append(original: str, generated: str) -> str:
    if not generated or len(generated) > MAX_GENERATED_CHARS:
        raise MiniLoopError("generated_size_invalid")
    if chr(96) * 3 in generated or generated.strip() != generated:
        raise MiniLoopError("markdown_or_whitespace_rejected")
    try:
        before, addition = ast.parse(original), ast.parse(generated)
    except SyntaxError:
        raise MiniLoopError("python_syntax_invalid") from None
    if len(addition.body) != 1 or not isinstance(addition.body[0], ast.FunctionDef):
        raise MiniLoopError("exactly_one_function_required")
    function = addition.body[0]
    if not function.name.startswith("test_") or function.decorator_list:
        raise MiniLoopError("test_function_shape_invalid")
    if function.args.args or function.args.posonlyargs or function.args.kwonlyargs:
        raise MiniLoopError("test_arguments_not_allowed")
    forbidden = (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.ClassDef,
                 ast.AsyncFunctionDef, ast.Lambda, ast.With, ast.AsyncWith)
    if any(isinstance(node, forbidden) for node in ast.walk(function)):
        raise MiniLoopError("unsafe_ast_node")
    forbidden_calls = {"eval", "exec", "compile", "__import__", "open", "input"}
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in forbidden_calls:
            raise MiniLoopError("unsafe_call")
    if any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == function.name for node in before.body):
        raise MiniLoopError("duplicate_test_name")
    candidate = original.rstrip() + "\n\n" + generated + "\n"
    try:
        after = ast.parse(candidate)
    except SyntaxError:
        raise MiniLoopError("combined_python_syntax_invalid") from None
    dump = lambda nodes: [ast.dump(node, include_attributes=False) for node in nodes]
    if len(after.body) != len(before.body) + 1 or dump(after.body[:-1]) != dump(before.body):
        raise MiniLoopError("append_only_structure_invalid")
    return candidate

def run() -> int:
    started = time.monotonic()
    evidence = {"schema": "mini-loop-evidence-v1", "timestamp": datetime.now(timezone.utc).isoformat(),
        "model": MODEL, "task": os.environ.get("MINI_LOOP_TASK", "").strip(), "target": TARGET,
        "status": "BLOCKED", "generation": "not_started", "validation": "not_started",
        "pytest": "not_started", "repository_modified": False, "failure_reason": None}
    code = 1
    try:
        task = evidence["task"]
        if not task or len(task) > 500:
            raise MiniLoopError("task_missing_or_too_long")
        source = (ROOT / SOURCE).read_text(encoding="utf-8")
        original = (ROOT / TARGET).read_text(encoding="utf-8")
        generated = generate_test(task, source, original)
        evidence["generation"] = "passed"
        candidate = validate_append(original, generated)
        evidence["validation"] = "passed"
        with tempfile.TemporaryDirectory(prefix="mini-loop-") as temp:
            sandbox = Path(temp) / "repo"
            shutil.copytree(ROOT, sandbox, ignore=shutil.ignore_patterns(".git", ".venv", "venv", "__pycache__", ".pytest_cache"))
            (sandbox / TARGET).write_text(candidate, encoding="utf-8")
            proc = subprocess.run([sys.executable, "-m", "pytest", "-q", TARGET], cwd=sandbox,
                text=True, capture_output=True, timeout=MAX_SECONDS,
                env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(sandbox), "HOME": temp, "PYTHONDONTWRITEBYTECODE": "1"})
            evidence["pytest"] = "passed" if proc.returncode == 0 else "failed"
            evidence["pytest_exit_code"] = proc.returncode
            evidence["pytest_output_tail"] = (proc.stdout + "\n" + proc.stderr)[-3000:]
            if proc.returncode:
                raise MiniLoopError("sandbox_pytest_failed")
        evidence["status"], code = "PASS", 0
    except subprocess.TimeoutExpired:
        evidence["failure_reason"] = "sandbox_pytest_timeout"
    except Exception as exc:
        evidence["failure_reason"] = str(exc)[:180] if isinstance(exc, MiniLoopError) else type(exc).__name__
    finally:
        evidence["elapsed_seconds"] = round(time.monotonic() - started, 2)
        output = Path(os.environ.get("MINI_LOOP_EVIDENCE", "mini-loop-evidence.json"))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False))
    return code

if __name__ == "__main__":
    raise SystemExit(run())

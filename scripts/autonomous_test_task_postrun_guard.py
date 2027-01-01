"""Fail-closed post-run verifier for run-local test-only admissions."""
from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from scripts.autonomous_task_target_allowlist import TARGETS, TEST_ONLY_TASK_SOURCES, TEST_ONLY_TASK_TARGETS

ALLOWED_TEST_PATHS = {test_path for _, test_path in TARGETS} | set(TEST_ONLY_TASK_TARGETS.values())

FORBIDDEN_CALLS = {
    "eval", "exec", "compile", "__import__", "open",
}
FORBIDDEN_ROOTS = {
    "subprocess", "socket", "requests", "urllib", "http", "ftplib",
}
FORBIDDEN_OS_CALLS = {
    "system", "popen", "spawn", "execv", "execve", "remove", "unlink",
}
# Block common escape hatches even when reached through an already-imported
# module or a pathlib object rather than a direct built-in call.
FORBIDDEN_NAMES = {
    "eval", "exec", "compile", "__import__", "open", "getattr", "setattr",
    "delattr", "globals", "locals", "vars", "breakpoint", "__builtins__",
}
FORBIDDEN_ATTRIBUTES = {
    "open", "unlink", "rmdir", "mkdir", "makedirs", "removedirs",
    "remove", "rmtree", "write_text", "write_bytes", "touch", "rename",
    "replace", "chmod", "chown", "symlink_to", "hardlink_to", "truncate",
    "system", "popen", "spawn", "execv", "execve", "run", "Popen",
    "connect", "create_connection", "urlopen", "request", "send", "recv",
    "loads", "load", "__globals__", "__builtins__", "__subclasses__",
    "__getattribute__", "__setattr__", "__delattr__",
}


def _function_name(node: ast.AST) -> str | None:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node.name
    return None


def _is_safe_tmp_path_write(call: ast.Call, function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    target = call.func
    if not isinstance(target, ast.Attribute) or target.attr not in {"write_bytes", "write_text"}:
        return False
    if not any(arg.arg == "tmp_path" for arg in function.args.args):
        return False
    receiver = target.value
    if (
        not isinstance(receiver, ast.BinOp)
        or not isinstance(receiver.op, ast.Div)
        or not isinstance(receiver.left, ast.Name)
        or receiver.left.id != "tmp_path"
        or not isinstance(receiver.right, ast.Constant)
        or not isinstance(receiver.right.value, str)
    ):
        return False
    basename = receiver.right.value
    if not basename or basename in {".", ".."} or "/" in basename or "\\\\" in basename:
        return False
    if len(call.args) != 1:
        return False
    if target.attr == "write_bytes":
        return not call.keywords
    return (
        len(call.keywords) == 1
        and call.keywords[0].arg == "encoding"
        and isinstance(call.keywords[0].value, ast.Constant)
        and call.keywords[0].value.value == "utf-8"
    )


def _reject_unsafe_test_body(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    *,
    allowed_imports: tuple[str, ...] = (),
    allow_exception_cause: bool = False,
) -> None:
    parents = {child: node for node in ast.walk(function) for child in ast.iter_child_nodes(node)}
    for node in ast.walk(function):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if ast.dump(node, include_attributes=False) not in allowed_imports:
                raise ValueError("new_test_must_not_add_imports")
        if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            raise ValueError("new_test_uses_forbidden_escape_hatch")
        if isinstance(node, ast.Attribute):
            if node.attr in {"write_bytes", "write_text"}:
                parent = parents.get(node)
                if not isinstance(parent, ast.Call) or parent.func is not node or not _is_safe_tmp_path_write(parent, function):
                    raise ValueError("new_test_uses_forbidden_attribute")
            elif (
                node.attr == "__cause__"
                and allow_exception_cause
                and isinstance(node.value, ast.Name)
                and node.value.id == "exc"
            ):
                pass
            elif node.attr in FORBIDDEN_ATTRIBUTES or (
                node.attr.startswith("__") and node.attr.endswith("__")
            ):
                raise ValueError("new_test_uses_forbidden_attribute")
        if isinstance(node, ast.Call):
            target = node.func
            if isinstance(target, ast.Name) and target.id in FORBIDDEN_CALLS:
                raise ValueError("new_test_uses_forbidden_dynamic_or_file_call")
            if isinstance(target, ast.Attribute):
                if target.attr in {"write_bytes", "write_text"} and not _is_safe_tmp_path_write(node, function):
                    raise ValueError("new_test_uses_forbidden_dynamic_or_file_call")
                if isinstance(target.value, ast.Name):
                    root, attr = target.value.id, target.attr
                    if root in FORBIDDEN_ROOTS:
                        raise ValueError("new_test_uses_forbidden_network_or_process_api")
                    if root == "os" and attr in FORBIDDEN_OS_CALLS:
                        raise ValueError("new_test_uses_forbidden_os_api")


def verify_append_only_test_change(
    original_text: str,
    produced_text: str,
    expected_module: str | None = None,
    expected_function: str | None = None,
) -> str:
    try:
        before = ast.parse(original_text)
        after = ast.parse(produced_text)
    except SyntaxError as exc:
        raise ValueError("test_file_ast_invalid") from exc

    old_nodes = before.body
    new_nodes = after.body
    # One narrowly allowlisted module-level import is needed by the safe_stock_quote
    # regression test. Imports inside the generated test body remain forbidden.
    expected_parts = expected_function.split(".") if isinstance(expected_function, str) else []
    expected_import_name = expected_parts[0] if expected_parts else ""
    def is_allowed_import(node: ast.AST) -> bool:
        if not isinstance(node, ast.ImportFrom):
            return False
        stock_import = (
            node.module == "core.stocks"
            and [(alias.name, alias.asname) for alias in node.names]
            == [("StockQuote", None), ("safe_stock_quote", None)]
        )
        target_import = (
            isinstance(expected_module, str)
            and bool(expected_parts)
            and node.module == expected_module
            and [(alias.name, alias.asname) for alias in node.names]
            == [(expected_import_name, None)]
        )
        return stock_import or target_import

    old_import_count = sum(1 for node in old_nodes if is_allowed_import(node))
    new_import_nodes = [node for node in new_nodes if is_allowed_import(node)]
    if old_import_count > 1 or len(new_import_nodes) > 1:
        raise ValueError("new_test_module_import_not_allowlisted")
    if len(new_import_nodes) not in {old_import_count, old_import_count + 1}:
        raise ValueError("new_test_module_import_not_allowlisted")
    retained_nodes = list(new_nodes)
    if len(new_import_nodes) == old_import_count + 1:
        retained_nodes.remove(new_import_nodes[0])
    if len(retained_nodes) != len(old_nodes) + 1:
        raise ValueError("change_must_append_exactly_one_top_level_test_function")

    for old, new in zip(old_nodes, retained_nodes[:len(old_nodes)]):
        if ast.dump(old, include_attributes=False) != ast.dump(new, include_attributes=False):
            raise ValueError("existing_test_file_ast_was_modified")

    added = retained_nodes[-1]
    name = _function_name(added)
    if not name or not name.startswith("test_"):
        raise ValueError("appended_node_is_not_a_pytest_test_function")
    # The github_api HTTPError regression needs three exact local imports and
    # BaseException.__cause__ inspection. Keep this exception bound to one
    # admitted source symbol and one generated test name; all other imports,
    # dunder access, network/process APIs, and filesystem operations stay denied.
    allowed_imports: tuple[str, ...] = ()
    allow_exception_cause = False
    if (
        expected_module == "scripts.universal_app_builder"
        and expected_function == "github_api"
        and name == "test_github_api_http_error_preserves_status_body_and_cause"
    ):
        allowed_imports = tuple(
            ast.dump(ast.parse(source).body[0], include_attributes=False)
            for source in (
                "import io",
                "from urllib.error import HTTPError",
                "from scripts import universal_app_builder",
            )
        )
        allow_exception_cause = True
    _reject_unsafe_test_body(
        added,
        allowed_imports=allowed_imports,
        allow_exception_cause=allow_exception_cause,
    )
    if expected_function is not None:
        target_imports = [
            node for node in new_nodes
            if isinstance(node, ast.ImportFrom)
            and node.module == expected_module
            and sum(alias.name == expected_import_name for alias in node.names) == 1
            and any(alias.name == expected_import_name and alias.asname is None for alias in node.names)
        ]
        if len(target_imports) != 1:
            raise ValueError("admitted_source_function_import_missing_or_ambiguous")
        if len(expected_parts) == 1:
            called = any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == expected_parts[0]
                for node in ast.walk(added)
            )
        else:
            class_name, method_name = expected_parts
            constructor_called = any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == class_name
                for node in ast.walk(added)
            )
            # A dataclass constructor invokes __post_init__ automatically.
            # Treat only the exact AgentEvent constructor as evidence for this
            # admitted source method; arbitrary helper calls remain insufficient.
            if expected_module == "core.agent_events" and class_name == "AgentEvent" and method_name == "__post_init__":
                called = constructor_called
            else:
                called = (
                    constructor_called
                    and any(
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr == method_name
                        for node in ast.walk(added)
                    )
                )
        if not called:
            raise ValueError("appended_test_does_not_call_admitted_source_function")
    return name


def _module_name_for_source_path(source_path: str) -> str:
    return source_path[:-3].replace("/", ".")


def _git_text(repo_root: Path, revision: str, path: str) -> str:
    result = subprocess.run(
        ["git", "show", f"{revision}:{path}"],
        cwd=repo_root, check=True, capture_output=True, text=True,
    )
    return result.stdout


def _is_provisional_rea_candidate(row: dict[str, Any], expected_base_sha: str) -> bool:
    """Accept only a fully bound provisional candidate while independent REA is pending."""
    postgen = row.get("post_generation_rea")
    rea = row.get("rea_artifact")
    recovery = row.get("recovery_ai")
    control_tower = row.get("control_tower")
    orchestration = control_tower.get("orchestration") if isinstance(control_tower, dict) else None
    return (
        row.get("status") == "BLOCKED"
        and row.get("exit_code") == 1
        and row.get("failure_reason") == "rea_artifact_hold"
        and row.get("provisional") is True
        and row.get("finalization_state") == "PROVISIONAL"
        and row.get("task_completed") is False
        and isinstance(postgen, dict)
        and postgen.get("status") == "PASS"
        and postgen.get("base_sha") == expected_base_sha
        and postgen.get("target_sha") == row.get("produced_sha")
        and postgen.get("diagnostic_only") is False
        and postgen.get("publish_gate_passed") is False
        and isinstance(postgen.get("diff_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", postgen["diff_sha256"]) is not None
        and isinstance(rea, dict)
        and rea.get("status") == "HOLD"
        and rea.get("reason_code") == "verification_incomplete"
        and rea.get("diff_scan") == "PASS"
        and rea.get("stop_state") == "INACTIVE"
        and rea.get("hold_state") == "CLEAR"
        and all(rea.get(key) is False for key in (
            "execution_authorized", "patch_authorized", "hold_clear_authorized", "merge_deploy_authorized"
        ))
        and isinstance(recovery, dict)
        and recovery.get("recorded") is False
        and recovery.get("status") == "PROVISIONAL"
        and isinstance(control_tower, dict)
        and control_tower.get("recorded") is False
        and isinstance(orchestration, dict)
        and orchestration.get("phase") == "PROVISIONAL"
        and orchestration.get("allow_continue") is False
        and orchestration.get("repair_executed") is False
    )


def verify_policy_run(
    policy: object,
    rows: list[dict[str, Any]],
    repo_root: Path,
    expected_base_sha: str,
) -> dict[str, Any]:
    if not isinstance(policy, dict):
        raise ValueError("policy_report_invalid")
    policy_status = policy.get("status")
    if policy_status == "POLICY_SKIPPED":
        return {"status": "POLICY_GUARD_SKIPPED", "reason": "no_policy_admission"}
    if policy_status != "POLICY_ADMITTED":
        raise ValueError("policy_report_status_invalid")
    task_id = policy.get("admitted_task_id")
    target = policy.get("admitted_allowed_path")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("admitted_task_id_missing")
    if not isinstance(target, str) or target not in ALLOWED_TEST_PATHS:
        raise ValueError("admitted_test_path_not_allowlisted")
    source_path = policy.get("admitted_source_path")
    source_function = policy.get("admitted_source_function")
    if task_id in TEST_ONLY_TASK_TARGETS:
        expected_source = TEST_ONLY_TASK_SOURCES.get(task_id)
        if (
            TEST_ONLY_TASK_TARGETS.get(task_id) != target
            or not isinstance(expected_source, tuple)
            or len(expected_source) != 2
            or source_path != expected_source[0]
            or source_function != expected_source[1]
        ):
            raise ValueError("admitted_source_path_does_not_match_allowlisted_test")
    else:
        paired_sources = [source for source, test in TARGETS if test == target]
        if len(paired_sources) != 1 or source_path != paired_sources[0]:
            raise ValueError("admitted_source_path_does_not_match_allowlisted_test")
    if not isinstance(source_function, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?", source_function):
        raise ValueError("admitted_source_function_invalid")
    if not rows:
        raise ValueError("policy_task_execution_evidence_missing_or_ambiguous")
    matching = [row for row in rows if row.get("task_id") == task_id]
    if len(matching) == 1 and len(rows) == 1:
        row = matching[0]
        provisional_candidate = _is_provisional_rea_candidate(row, expected_base_sha)
        if not (
            (row.get("status") in {"PASS", "NO_CHANGE"} and row.get("exit_code") == 0)
            or provisional_candidate
        ):
            raise ValueError("policy_task_did_not_complete_successfully")
    else:
        raise ValueError("policy_task_execution_evidence_missing_or_ambiguous")
    base_sha = row.get("base_sha")
    produced_sha = row.get("produced_sha")
    if base_sha != expected_base_sha or not isinstance(produced_sha, str):
        raise ValueError("policy_task_sha_evidence_invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", produced_sha):
        raise ValueError("policy_task_produced_sha_malformed")
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo_root,
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    if provisional_candidate:
        subprocess.run(
            ["git", "cat-file", "-e", produced_sha + "^{commit}"],
            cwd=repo_root, check=True, capture_output=True, text=True,
        )
    elif head_sha != produced_sha:
        raise ValueError("policy_task_produced_sha_is_not_checked_out_head")
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", base_sha, produced_sha],
        cwd=repo_root, check=True, capture_output=True, text=True,
    )
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=repo_root, check=True, capture_output=True, text=True,
    ).stdout
    allowed_untracked = {
        "artifacts/maintenance-ai/diagnosis.json",
        "artifacts/debug-agent/diagnosis.json",
    }
    unexpected_status = []
    for line in status.splitlines():
        if line.startswith("?? ") and line[3:] in allowed_untracked:
            continue
        unexpected_status.append(line)
    if unexpected_status:
        raise ValueError("policy_task_worktree_not_clean_after_commit")
    subprocess.run(
        ["git", "diff", "--check", base_sha, produced_sha],
        cwd=repo_root, check=True, capture_output=True, text=True,
    )
    diff = subprocess.run(
        ["git", "diff", "--no-renames", "--name-only", base_sha, produced_sha],
        cwd=repo_root, check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    if row["status"] == "NO_CHANGE":
        if diff or base_sha != produced_sha:
            raise ValueError("no_change_task_produced_unexpected_diff")
        return {"status": "POLICY_GUARD_PASS", "task_id": task_id, "change": "NO_CHANGE"}
    if diff != [target]:
        raise ValueError("policy_task_changed_unexpected_paths_or_multiple_files")
    source_text = _git_text(repo_root, base_sha, source_path)
    try:
        source_tree = ast.parse(source_text)
    except SyntaxError as exc:
        raise ValueError("admitted_source_file_ast_invalid") from exc
    source_parts = source_function.split(".")
    if len(source_parts) == 1:
        source_found = any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == source_parts[0]
            for node in source_tree.body
        )
    else:
        source_found = any(
            isinstance(node, ast.ClassDef)
            and node.name == source_parts[0]
            and any(
                isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                and member.name == source_parts[1]
                for member in node.body
            )
            for node in source_tree.body
        )
    if not source_found:
        raise ValueError("admitted_source_function_not_found_in_base")
    before = _git_text(repo_root, base_sha, target)
    after = _git_text(repo_root, produced_sha, target)
    expected_module = _module_name_for_source_path(source_path)
    function_name = verify_append_only_test_change(
        before, after, expected_module=expected_module, expected_function=source_function
    )
    return {
        "status": "POLICY_GUARD_PROVISIONAL_PENDING_REA" if provisional_candidate else "POLICY_GUARD_PASS",
        "task_id": task_id,
        "change": "APPENDED_ONE_TEST",
        "test_function": function_name,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--policy-report", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--base-sha", required=True)
    args = parser.parse_args()
    try:
        policy = json.loads(args.policy_report.read_text(encoding="utf-8"))
        rows = []
        # Only an explicit POLICY_SKIPPED report permits absent execution evidence.
        # Unknown and POLICY_BLOCKED statuses fail closed.
        if not isinstance(policy, dict):
            raise ValueError("policy_report_invalid")
        policy_status = policy.get("status")
        if policy_status == "POLICY_SKIPPED":
            pass
        elif policy_status == "POLICY_ADMITTED":
            if not args.results.is_file():
                raise ValueError("policy_admitted_results_file_missing")
            for line in args.results.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        raise ValueError("task_result_row_invalid")
                    rows.append(item)
        else:
            raise ValueError("policy_report_status_invalid")
        result = verify_policy_run(policy, rows, args.repo_root, args.base_sha)
    except (OSError, UnicodeError, json.JSONDecodeError, subprocess.CalledProcessError, ValueError) as exc:
        print("AUTONOMOUS_TEST_POSTRUN_BLOCKED: " + str(exc))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Conservative diff-based detector for suspicious test weakening.

This is a signal for human review, not a proof that all test tampering is detected.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

CHECKER_VERSION = "1.1.0"
HEX40 = re.compile(r"[0-9a-f]{40}")
ADD_PATTERNS = (
    re.compile(r"\bpytest\s*\.\s*mark\s*\.\s*(?:skip|skipif|xfail)\b"),
    re.compile(r"\bpytest\s*\.\s*(?:skip|xfail)\s*\("),
    re.compile(r"\b(?:unittest\s*\.\s*)?skip(?:If|Unless)?\s*\("),
    re.compile(r"\bskipTest\s*\("),
)
DELETE_PATTERNS = (
    re.compile(r"\bassert\b"),
    re.compile(r"\bpytest\s*\.\s*raises\b"),
    re.compile(r"\b(?:assertEqual|assertTrue|assertFalse|assertRaises|assertIn|assertNotIn)\s*\("),
)


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    ).stdout



def _dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _quarantine_markers(ref: str) -> set[tuple[str, str, str]]:
    """Return AST-backed quarantine decorators in tracked test modules."""
    paths = _git("ls-tree", "-r", "--name-only", ref, "--", "tests/").splitlines()
    markers: set[tuple[str, str, str]] = set()
    for path in paths:
        if not path.endswith(".py"):
            continue
        source = _git("show", f"{ref}:{path}")
        tree = ast.parse(source, filename=path)

        def add_marker(expr: ast.AST, name: str) -> None:
            target = expr.func if isinstance(expr, ast.Call) else expr
            if _dotted_name(target) == "pytest.mark.quarantine":
                markers.add((path, name, ast.dump(expr, include_attributes=False)))

        def walk(node: ast.AST, scope: str) -> None:
            body = getattr(node, "body", ())
            if not isinstance(body, list):
                return
            for child in body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    name = f"{scope}.{child.name}" if scope else child.name
                    for decorator in child.decorator_list:
                        add_marker(decorator, name)
                    walk(child, name)
                elif isinstance(child, (ast.Assign, ast.AnnAssign)):
                    targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                    if any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in targets):
                        value = child.value
                        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
                            for entry in value.elts:
                                add_marker(entry, f"{scope}.pytestmark")
                        elif value is not None:
                            add_marker(value, f"{scope}.pytestmark")
                elif isinstance(child, (ast.If, ast.Try, ast.With, ast.For, ast.AsyncFor, ast.While)):
                    for field in ("body", "orelse", "finalbody"):
                        nested = getattr(child, field, ())
                        if isinstance(nested, list):
                            for entry in nested:
                                walk(entry, scope)
        walk(tree, "")
    return markers


def _quarantine_policy_intact(ref: str) -> bool:
    config = _git("show", f"{ref}:pytest.ini")
    workflow = _git("show", f"{ref}:.github/workflows/pytest.yml")
    pregate = _git("show", f"{ref}:scripts/pregate_local.py")
    ttl_checker = _git("show", f"{ref}:scripts/check_quarantine_ttl.py")
    required = (
        "addopts = -p scripts.quarantine_policy" in config,
        "quarantine(reason, issue, expires)" in config,
        "filterwarnings =\n    error" in config,
        'pytest -v -m "not quarantine"' in workflow,
        "pytest -q -m quarantine" in workflow,
        "Quarantine observation (non-blocking)" in workflow,
        "Check quarantine TTL and metadata (strict)" in workflow,
        "scripts/check_quarantine_ttl.py" in workflow,
        "ISSUE_PATTERN" in ttl_checker and "ast.parse" in ttl_checker,
        '"-m", "not quarantine"' in pregate,
        '"-m", "quarantine"' in pregate,
    )
    return all(required)


def inspect_diff(base_ref: str, head_ref: str, *, max_diff_bytes: int = 1_000_000) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema_version": 1,
        "checker_version": CHECKER_VERSION,
        "base_sha": None,
        "head_sha": None,
        "diff_sha256": None,
        "test_tampering": True,
        "blockers": 1,
        "findings": [],
        "status": "BLOCKED",
    }
    try:
        base_sha = _git("rev-parse", "--verify", f"{base_ref}^{{commit}}").strip()
        head_sha = _git("rev-parse", "--verify", f"{head_ref}^{{commit}}").strip()
        if not HEX40.fullmatch(base_sha) or not HEX40.fullmatch(head_sha):
            raise ValueError("invalid_git_commit_identity")
        full_patch = _git("diff", "--no-ext-diff", "--no-renames",
                          f"{base_sha}...{head_sha}")
        test_patch = _git("diff", "--no-ext-diff", "--no-renames", "--unified=0",
                          f"{base_sha}...{head_sha}", "--", "tests/")
        patch_bytes = len(full_patch.encode("utf-8"))
        result.update(
            base_sha=base_sha, head_sha=head_sha,
            diff_sha256=hashlib.sha256(full_patch.encode("utf-8")).hexdigest(),
            diff_bytes=patch_bytes, max_diff_bytes=max_diff_bytes,
        )
        findings = []
        base_quarantine = _quarantine_markers(base_sha)
        head_quarantine = _quarantine_markers(head_sha)
        if base_quarantine != head_quarantine:
            findings.append({
                "kind": "quarantine_marker_changed",
                "added": len(head_quarantine - base_quarantine),
                "removed": len(base_quarantine - head_quarantine),
            })
        if not _quarantine_policy_intact(head_sha):
            findings.append({"kind": "quarantine_gate_policy_weakened"})
        if type(max_diff_bytes) is not int or max_diff_bytes < 1:
            raise ValueError("invalid_max_diff_bytes")
        if patch_bytes > max_diff_bytes:
            findings.append({"kind": "diff_too_large", "diff_bytes": patch_bytes})
        # Track assertion changes per file. A replaced assertion is not a
        # weakened test merely because its old source line disappeared.
        removed_assertions: dict[str, list[int]] = {}
        added_assertions: dict[str, list[int]] = {}
        current_file = ""
        for line_no, line in enumerate(test_patch.splitlines(), 1):
            if line.startswith("+++ b/"):
                current_file = line[6:]
                continue
            if line.startswith("--- ") or line.startswith("+++ ") or not line:
                continue
            if line.startswith("+"):
                body = line[1:]
                if any(pattern.search(body) for pattern in ADD_PATTERNS):
                    findings.append({"kind": "added_skip_or_xfail", "diff_line": line_no})
                if any(pattern.search(body) for pattern in DELETE_PATTERNS):
                    added_assertions.setdefault(current_file, []).append(line_no)
            elif line.startswith("-"):
                body = line[1:]
                if any(pattern.search(body) for pattern in DELETE_PATTERNS):
                    removed_assertions.setdefault(current_file, []).append(line_no)
        for path, removed_lines in removed_assertions.items():
            added_lines = added_assertions.get(path, [])
            for line_no in removed_lines[len(added_lines):]:
                findings.append({"kind": "removed_assertion", "diff_line": line_no})
        result["findings"] = findings
        result["blockers"] = len(findings)
        result["test_tampering"] = bool(findings)
        result["status"] = "BLOCKED" if findings else "CLEAR"
    except Exception as exc:
        result["error_code"] = type(exc).__name__
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--head-ref", default="HEAD")
    parser.add_argument("--max-diff-bytes", type=int, default=1_000_000)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = inspect_diff(args.base_ref, args.head_ref, max_diff_bytes=args.max_diff_bytes)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.out.with_name(args.out.name + ".tmp")
    temporary.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.out)
    print("TEST_TAMPERING_CHECK=" + result["status"])
    return 1 if result["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())

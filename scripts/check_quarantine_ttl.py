"""AST-based quarantine metadata and expiry audit."""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

ISSUE_PATTERN = re.compile(r"(?:#[1-9][0-9]*|[A-Z][A-Z0-9]+-[1-9][0-9]*|https://github\.com/nonkun12/line-bot/issues/[1-9][0-9]*)\Z")
REQUIRED = {"reason", "issue", "expires"}


@dataclass
class Finding:
    file: str
    line: int
    node: str
    kind: str
    severity: str
    message: str




def _dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _is_quarantine_call(expr: ast.expr) -> ast.Call | None:
    if not isinstance(expr, ast.Call):
        return None
    func = expr.func
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "quarantine"
        and isinstance(func.value, ast.Attribute)
        and func.value.attr == "mark"
    ):
        return expr
    if isinstance(func, ast.Name) and func.id == "quarantine":
        return expr
    return None


def _extract_kwargs(call: ast.Call) -> tuple[dict[str, str | None], list[str]]:
    values: dict[str, str | None] = {}
    errors: list[str] = []
    if call.args:
        errors.append("positional arguments are forbidden")
    for keyword in call.keywords:
        if keyword.arg is None:
            errors.append("keyword unpacking is forbidden")
            continue
        if keyword.arg in values:
            errors.append(f"duplicate keyword: {keyword.arg}")
            continue
        value = keyword.value
        values[keyword.arg] = (
            value.value if isinstance(value, ast.Constant) and isinstance(value.value, str)
            else None
        )
    return values, errors


def _marker_calls(expr: ast.expr) -> list[ast.Call]:
    call = _is_quarantine_call(expr)
    if call is not None:
        return [call]
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return [found for element in expr.elts for found in _marker_calls(element)]
    return []


def scan_file(path: Path, as_of: date, max_ttl_days: int, warn_days: int) -> list[Finding]:
    findings: list[Finding] = []
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    candidates: list[tuple[int, str, ast.Call]] = []

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for decorator in node.decorator_list:
                call = _is_quarantine_call(decorator)
                if call is not None:
                    candidates.append((decorator.lineno, node.name, call))
                elif _dotted_name(decorator) == "pytest.mark.quarantine":
                    findings.append(Finding(str(path), decorator.lineno, node.name,
                                             "MISSING_META", "FAIL",
                                             "quarantine marker must use literal reason, issue, and expires keyword arguments"))
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(target, ast.Name) and target.id == "pytestmark" for target in targets):
                value = node.value
                if value is not None:
                    for call in _marker_calls(value):
                        candidates.append((call.lineno, "pytestmark", call))

    for lineno, name, call in candidates:
        kwargs, syntax_errors = _extract_kwargs(call)
        for error in syntax_errors:
            findings.append(Finding(str(path), lineno, name, "INVALID_SYNTAX", "FAIL", error))
        unknown = set(kwargs) - REQUIRED
        missing = REQUIRED - set(kwargs)
        if unknown:
            findings.append(Finding(str(path), lineno, name, "UNKNOWN_META", "FAIL",
                                    f"Unknown quarantine metadata: {', '.join(sorted(unknown))}"))
        if missing:
            findings.append(Finding(str(path), lineno, name, "MISSING_META", "FAIL",
                                    f"Missing quarantine metadata: {', '.join(sorted(missing))}"))
        if syntax_errors or unknown or missing:
            continue

        reason, issue, expires = (kwargs[key] for key in ("reason", "issue", "expires"))
        if not reason or not reason.strip():
            findings.append(Finding(str(path), lineno, name, "MISSING_META", "FAIL", "reason must be a non-empty literal string"))
        if not issue or not ISSUE_PATTERN.fullmatch(issue):
            findings.append(Finding(str(path), lineno, name, "INVALID_ISSUE", "FAIL",
                                    f"Invalid issue reference {issue!r}; use #123, ABC-123, or this repository's issue URL"))
        if not expires:
            findings.append(Finding(str(path), lineno, name, "INVALID_DATE", "FAIL", "expires must be a literal YYYY-MM-DD string"))
            continue
        try:
            expiry = datetime.strptime(expires, "%Y-%m-%d").date()
        except ValueError:
            findings.append(Finding(str(path), lineno, name, "INVALID_DATE", "FAIL",
                                    f"Invalid expires date {expires!r}; expected YYYY-MM-DD"))
            continue
        remaining = (expiry - as_of).days
        if remaining < 0:
            findings.append(Finding(str(path), lineno, name, "EXPIRED", "FAIL",
                                    f"Quarantine expired on {expires} ({abs(remaining)}d overdue; issue={issue})"))
        elif remaining > max_ttl_days:
            findings.append(Finding(str(path), lineno, name, "TTL_TOO_LONG", "FAIL",
                                    f"Quarantine TTL {remaining}d exceeds max {max_ttl_days}d"))
        elif remaining <= warn_days:
            findings.append(Finding(str(path), lineno, name, "EXPIRING_SOON", "WARN",
                                    f"Quarantine expires in {remaining}d ({expires}; issue={issue})"))
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests-dir", type=Path, default=Path("tests"))
    parser.add_argument("--as-of", default="", help="YYYY-MM-DD; default: today")
    parser.add_argument("--max-ttl-days", type=int, default=30)
    parser.add_argument("--warn-days", type=int, default=5)
    parser.add_argument("--out", type=Path, default=Path(".loop_artifacts/quarantine_report.json"))
    parser.add_argument("--strict", action="store_true", help="Exit 1 on FAIL findings")
    args = parser.parse_args()
    if args.max_ttl_days < 1 or args.warn_days < 0 or args.warn_days > args.max_ttl_days:
        parser.error("require max-ttl-days >= 1 and 0 <= warn-days <= max-ttl-days")
    try:
        as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date() if args.as_of else date.today()
    except ValueError:
        parser.error("--as-of must be YYYY-MM-DD")

    files = sorted(args.tests_dir.rglob("test_*.py")) if args.tests_dir.exists() else []
    findings: list[Finding] = []
    parse_errors: list[Finding] = []
    for path in files:
        try:
            findings.extend(scan_file(path, as_of, args.max_ttl_days, args.warn_days))
        except (OSError, SyntaxError, UnicodeError) as exc:
            parse_errors.append(Finding(str(path), getattr(exc, "lineno", 0) or 0, "<module>",
                                        "AST_PARSE_ERROR", "FAIL", str(exc)))
    findings.extend(parse_errors)
    fails = [item for item in findings if item.severity == "FAIL"]
    warns = [item for item in findings if item.severity == "WARN"]
    report = {
        "schema_version": 1, "as_of": as_of.isoformat(), "scanned_files": len(files),
        "fail_count": len(fails), "warn_count": len(warns),
        "findings": [asdict(item) for item in findings],
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for item in findings:
        prefix = "::error::" if item.severity == "FAIL" else "::warning::"
        print(f"{prefix}{item.file}:{item.line} [{item.kind}] {item.message}", file=sys.stderr)
    print(f"QUARANTINE_TTL_AUDIT files={len(files)} fails={len(fails)} warns={len(warns)}")
    return 1 if args.strict and fails else 0


if __name__ == "__main__":
    raise SystemExit(main())

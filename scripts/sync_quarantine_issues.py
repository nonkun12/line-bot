"""Plan or synchronize GitHub Issues for quarantine TTL findings.

The default mode is a dry run. With --repo and a token, dry runs perform
read-only issue discovery; --apply is required for writes. Resolved findings
are comments only and are never automatically closed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

API_ROOT = "https://api.github.com"
LABEL = "quarantine-ttl"
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
FINGERPRINT_LINE_RE = re.compile(r"^fingerprint: `([0-9a-f]{64})`$")
COMMENT_MARKER_RE = re.compile(
    r"<!-- quarantine-sync: fp=([0-9a-f]{64}) as_of=(\\d{4}-\\d{2}-\\d{2}) kind=([A-Za-z0-9_-]+) -->"
)
TARGET_SEVERITIES = {"FAIL"}
VALID_ACTIONS = frozenset({"CREATE", "COMMENT", "CLOSE_CANDIDATE"})
DEFAULT_ALLOWED_ACTIONS = frozenset({"CREATE", "COMMENT"})


@dataclass(frozen=True)
class IssueAction:
    action: str
    fingerprint: str
    title: str
    body: str
    issue_number: int | None = None


def make_fingerprint(finding: dict[str, Any]) -> str:
    """Stable identity excludes line number and message text."""
    parts = (str(finding.get("file", "")), str(finding.get("node", "")),
             str(finding.get("kind", "")))
    raw = ":".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _api_request_with_headers(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
    timeout_sec: int = 15,
) -> tuple[Any, dict[str, str]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url=url, data=data, method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "quarantine-issue-sync",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_sec) as response:
            raw = response.read().decode("utf-8")
            headers = {key.lower(): value for key, value in response.headers.items()}
            return (json.loads(raw) if raw else None), headers
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API {method} failed ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"GitHub API request failed: {exc}") from exc


def _api_request(method: str, url: str, token: str,
                 payload: dict[str, Any] | None = None,
                 timeout_sec: int = 15) -> Any:
    result, _ = _api_request_with_headers(method, url, token, payload, timeout_sec)
    return result


def _next_link(link_header: str) -> str | None:
    for part in link_header.split(","):
        match = re.match(r'\s*<([^>]+)>\s*;\s*rel="next"', part)
        if match:
            return match.group(1)
    return None


def list_open_quarantine_issues(
    repo: str, token: str, max_pages: int = 10
) -> dict[str, dict[str, Any]]:
    """Read all matching Issues, failing closed if the bounded scan is incomplete."""
    if isinstance(max_pages, bool) or not isinstance(max_pages, int) or max_pages < 1:
        raise ValueError("max_pages must be a positive integer")
    encoded_repo = urllib.parse.quote(repo, safe="/")
    url: str | None = (
        f"{API_ROOT}/repos/{encoded_repo}/issues"
        f"?state=open&labels={urllib.parse.quote(LABEL)}&per_page=100"
    )
    expected_path = f"/repos/{encoded_repo}/issues"
    indexed: dict[str, dict[str, Any]] = {}
    visited: set[str] = set()
    pages = 0
    while url:
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "api.github.com"
            or parsed.path != expected_path
        ):
            raise RuntimeError("GitHub pagination URL escaped the expected repository API endpoint")
        if url in visited:
            raise RuntimeError("GitHub API pagination loop detected")
        if pages >= max_pages:
            raise RuntimeError(
                f"GitHub Issue pagination exceeded max_pages={max_pages}; "
                "refusing to use an incomplete fingerprint index"
            )
        visited.add(url)
        request = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "quarantine-issue-sync",
        })
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                items = json.loads(response.read().decode("utf-8"))
                next_url = _next_link(response.headers.get("Link", ""))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"GitHub issue listing failed ({exc.code}): {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"GitHub issue listing failed: {exc}") from exc
        if not isinstance(items, list):
            raise RuntimeError("GitHub issue listing returned a non-list response")
        pages += 1
        for issue in items:
            if not isinstance(issue, dict) or "pull_request" in issue:
                continue
            body = str(issue.get("body") or "")
            for line in body.splitlines():
                match = FINGERPRINT_LINE_RE.fullmatch(line.strip())
                if match:
                    fp = match.group(1)
                    # Keep the lowest-numbered issue if historical duplicates exist.
                    previous = indexed.get(fp)
                    if previous is None or int(issue["number"]) < int(previous["number"]):
                        indexed[fp] = issue
                    break
        url = next_url
    return indexed


def _target_findings(report: dict[str, Any], include_warnings: bool) -> list[dict[str, Any]]:
    findings = report.get("findings")
    if not isinstance(findings, list):
        raise ValueError("report.findings must be a list")
    selected: dict[str, dict[str, Any]] = {}
    allowed = TARGET_SEVERITIES | ({"WARN"} if include_warnings else set())
    for item in findings:
        if not isinstance(item, dict):
            raise ValueError("each report finding must be an object")
        severity = str(item.get("severity", ""))
        if severity not in allowed and item.get("kind") != "EXPIRED":
            continue
        fp = make_fingerprint(item)
        # Stable deterministic representative when a report repeats a key.
        previous = selected.get(fp)
        if previous is None or (
            str(item.get("message", "")), str(item.get("line", ""))
        ) < (
            str(previous.get("message", "")), str(previous.get("line", ""))
        ):
            selected[fp] = item
    return [selected[key] for key in sorted(selected)]


def plan_actions(report: dict[str, Any],
                 existing_by_fp: dict[str, dict[str, Any]],
                 close_resolved: bool = False,
                 include_warnings: bool = False) -> list[IssueAction]:
    as_of = str(report.get("as_of", "unknown"))
    findings = _target_findings(report, include_warnings)
    actions: list[IssueAction] = []
    seen: set[str] = set()
    for item in findings:
        fp = make_fingerprint(item)
        seen.add(fp)
        file_path = str(item.get("file", ""))
        node = str(item.get("node", ""))
        kind = str(item.get("kind", ""))
        line = item.get("line", "")
        message = str(item.get("message", ""))
        title = f"[quarantine-ttl] {kind}: {node} ({file_path})"[:240]
        marker = f"<!-- quarantine-sync: fp={fp} as_of={as_of} kind={kind} -->"
        body = (
            f"fingerprint: `{fp}`\n"
            f"- **As of:** `{as_of}`\n"
            f"- **Location:** `{file_path}:{line}` (`{node}`)\n"
            f"- **Kind:** `{kind}`\n"
            f"- **Severity:** `{item.get('severity', '')}`\n"
            f"- **Detail:** {message}\n"
            f"\n{marker}"
        )
        existing = existing_by_fp.get(fp)
        if existing is None:
            actions.append(IssueAction("CREATE", fp, title, body))
        else:
            actions.append(IssueAction(
                "COMMENT", fp, title,
                f"再検知されました（{as_of}）。\n\n{body}",
                int(existing["number"]),
            ))
    if close_resolved:
        for fp, issue in sorted(existing_by_fp.items()):
            if fp not in seen:
                actions.append(IssueAction(
                    "CLOSE_CANDIDATE", fp, str(issue.get("title", "")),
                    f"対象 fingerprint `{fp}` は {as_of} 時点で今回のレポートから検出されませんでした。"
                    " 自動クローズは行いません。人手または独立検証後に状態を確認してください。"
                    f"\\n\\n<!-- quarantine-sync: fp={fp} as_of={as_of} kind=resolved -->",
                    int(issue["number"]),
                ))
    return actions


def parse_allowed_actions(raw: str) -> set[str]:
    """Parse an explicit action allowlist; reject unknown values."""
    actions = {item.strip().upper() for item in raw.split(",") if item.strip()}
    if not actions:
        raise ValueError("--allow-actions must contain at least one action")
    unknown = actions - VALID_ACTIONS
    if unknown:
        raise ValueError(f"Unknown actions in --allow-actions: {sorted(unknown)}")
    return actions


def filter_actions(actions: list[IssueAction], allowed: set[str]) -> list[IssueAction]:
    """Return only explicitly permitted actions."""
    return [action for action in actions if action.action in allowed]


def _has_comment_marker(
    repo: str, token: str, issue_number: int, marker: str, as_of: str,
    max_pages: int = 10,
) -> bool:
    encoded_repo = urllib.parse.quote(repo, safe="/")
    encoded_since = urllib.parse.quote(f"{as_of}T00:00:00Z")
    expected_path = f"/repos/{encoded_repo}/issues/{issue_number}/comments"
    url: str | None = (
        f"{API_ROOT}{expected_path}?since={encoded_since}"
        "&per_page=100&sort=created&direction=desc"
    )
    visited: set[str] = set()
    pages = 0
    while url:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "api.github.com" or parsed.path != expected_path:
            raise RuntimeError("GitHub comment pagination URL escaped the expected API endpoint")
        if url in visited:
            raise RuntimeError("GitHub comment pagination loop detected")
        if pages >= max_pages:
            raise RuntimeError("GitHub comment scan exceeded max_pages; refusing a possibly duplicate write")
        visited.add(url)
        comments, headers = _api_request_with_headers("GET", url, token)
        if not isinstance(comments, list):
            raise RuntimeError("GitHub comment listing returned a non-list response")
        if any(isinstance(item, dict) and marker in str(item.get("body") or "") for item in comments):
            return True
        pages += 1
        url = _next_link(headers.get("link", ""))
    return False


def apply_actions(repo: str, token: str, actions: list[IssueAction]) -> None:
    encoded_repo = urllib.parse.quote(repo, safe="/")
    for action in actions:
        if action.action == "CREATE":
            _api_request("POST", f"{API_ROOT}/repos/{encoded_repo}/issues", token,
                         {"title": action.title, "body": action.body, "labels": [LABEL]})
        elif action.action in {"COMMENT", "CLOSE_CANDIDATE"} and action.issue_number is not None:
            match = COMMENT_MARKER_RE.search(action.body)
            if match is None:
                raise RuntimeError("Comment action is missing its idempotency marker; refusing write")
            marker = match.group(0)
            as_of = match.group(2)
            if _has_comment_marker(repo, token, action.issue_number, marker, as_of):
                continue
            _api_request(
                "POST",
                f"{API_ROOT}/repos/{encoded_repo}/issues/{action.issue_number}/comments",
                token, {"body": action.body},
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--repo", default="")
    parser.add_argument("--token-env", default="GITHUB_TOKEN")
    parser.add_argument("--plan-out", type=Path,
                        default=Path(".loop_artifacts/quarantine_issue_plan.json"))
    parser.add_argument("--close-resolved", action="store_true",
                        help="Comment on missing fingerprints; never close Issues")
    parser.add_argument("--include-warnings", action="store_true")
    parser.add_argument(
        "--allow-actions", default="CREATE,COMMENT",
        help="Comma-separated action allowlist: CREATE,COMMENT,CLOSE_CANDIDATE",
    )
    parser.add_argument("--apply", action="store_true",
                        help="Write CREATE/COMMENT actions (default: dry-run)")
    args = parser.parse_args()

    report = json.loads(args.report.read_text(encoding="utf-8"))
    token = os.environ.get(args.token_env, "")
    existing: dict[str, dict[str, Any]] = {}
    if args.repo and token:
        existing = list_open_quarantine_issues(args.repo, token)
    elif args.apply:
        parser.error("--repo and token environment variable are required with --apply")

    try:
        allowed_actions = parse_allowed_actions(args.allow_actions)
    except ValueError as exc:
        parser.error(str(exc))
    actions = filter_actions(
        plan_actions(report, existing, args.close_resolved, args.include_warnings),
        allowed_actions,
    )
    args.plan_out.parent.mkdir(parents=True, exist_ok=True)
    plan = {
        "schema_version": 1,
        "mode": "apply" if args.apply else "dry-run",
        "existing_issue_lookup": "completed" if args.repo and token else "skipped",
        "automatic_close": False,
        "actions": [asdict(action) for action in actions],
    }
    args.plan_out.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    if args.apply:
        apply_actions(args.repo, token, actions)
        print(f"Applied {len(actions)} issue actions; no Issues were closed.")
    else:
        print(f"[DRY-RUN] Planned {len(actions)} actions -> {args.plan_out}")
        if not (args.repo and token):
            print("NOTE: existing Issue lookup skipped; CREATE actions are provisional.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

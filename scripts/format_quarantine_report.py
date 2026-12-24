"""Format quarantine TTL findings as Markdown and a Slack-compatible webhook payload."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


def load_report(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise ValueError(f"Invalid quarantine report structure: {path}")
    if not all(isinstance(item, dict) for item in data["findings"]):
        raise ValueError(f"Invalid finding entry in quarantine report: {path}")
    return data


def _escape_md_cell(value: str) -> str:
    # Preserve already escaped pipes so formatting is idempotent.
    value = re.sub(r"(?<!\\)\|", r"\|", value)
    return value.replace("\r", " ").replace("\n", " ")

def _findings(report: dict[str, Any], severity: str) -> list[dict[str, Any]]:
    return [item for item in report["findings"] if item.get("severity") == severity]


def build_markdown(report: dict[str, Any], repo: str = "", run_url: str = "") -> str:
    fails = _findings(report, "FAIL")
    warns = _findings(report, "WARN")
    lines = [
        "## Quarantine TTL Report",
        f"- **As of:** `{_escape_md_cell(str(report.get('as_of', '')))}`",
        f"- **Scanned files:** `{int(report.get('scanned_files', 0))}`",
        f"- FAIL (Expired / Invalid): `{len(fails)}`",
        f"- WARN (Expiring soon): `{len(warns)}`",
    ]
    if repo:
        lines.append(f"- **Repository:** `{_escape_md_cell(repo)}`")
    if run_url:
        lines.append(f"- **Workflow Run:** {run_url}")

    def append_section(title: str, items: list[dict[str, Any]]) -> None:
        lines.extend(["", f"### {title}"])
        if not items:
            lines.append("_該当なし_")
            return
        lines.extend(["| Kind | Target | Message |", "| :--- | :--- | :--- |"])
        for item in items:
            kind = _escape_md_cell(str(item.get("kind", "")))
            loc = _escape_md_cell(
                f"{item.get('file', '')}:{item.get('line', '')} ({item.get('node', '')})"
            )
            msg = _escape_md_cell(str(item.get("message", "")))
            lines.append(f"| `{kind}` | {loc} | {msg} |")

    append_section("期限切れ・要対応（FAIL）", fails)
    append_section("期限間近（WARN）", warns)
    return "\n".join(lines) + "\n"


def build_webhook_payload(report: dict[str, Any], repo: str = "", run_url: str = "") -> dict[str, Any]:
    fails = _findings(report, "FAIL")
    warns = _findings(report, "WARN")
    as_of = str(report.get("as_of", ""))
    prefix = f"[{repo}] " if repo else ""
    summary = f"{prefix}Quarantine TTL ({as_of}): FAIL={len(fails)}, WARN={len(warns)}"

    def fmt_lines(items: list[dict[str, Any]], limit: int = 8) -> str:
        if not items:
            return "- なし"
        output = []
        for item in items[:limit]:
            loc = f"{item.get('file', '')}:{item.get('line', '')}"
            kind = str(item.get("kind", "")).replace("*", "")
            msg = str(item.get("message", "")).replace("\n", " ")
            output.append(f"- *[{kind}]* `{loc}` — {msg}")
        if len(items) > limit:
            output.append(f"- ...他 {len(items) - limit} 件")
        return "\n".join(output)

    header = f"{prefix}Quarantine TTL Alert ({as_of})"
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": header[:150]}},
        {"type": "section", "fields": [
            {"type": "mrkdwn", "text": f"*FAIL:* `{len(fails)}`"},
            {"type": "mrkdwn", "text": f"*WARN:* `{len(warns)}`"},
        ]},
        {"type": "section", "text": {"type": "mrkdwn",
            "text": f"*期限切れ・要対応 (FAIL)*\n{fmt_lines(fails)}"[:3000]}},
        {"type": "section", "text": {"type": "mrkdwn",
            "text": f"*期限間近 (WARN)*\n{fmt_lines(warns)}"[:3000]}},
    ]
    if run_url:
        blocks.append({"type": "context", "elements": [
            {"type": "mrkdwn", "text": f"<{run_url}|Workflow Run を開く>"}
        ]})
    return {"text": summary, "blocks": blocks}


def post_webhook(url: str, payload: dict[str, Any], timeout_sec: int = 10) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Webhook URL must be an absolute HTTPS URL")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url=url, data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_sec) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"Webhook returned HTTP {response.status}")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Webhook request failed: {exc}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--md-out", type=Path, default=Path(".loop_artifacts/quarantine_summary.md"))
    parser.add_argument("--payload-out", type=Path, default=Path(".loop_artifacts/quarantine_webhook.json"))
    parser.add_argument("--repo", default="")
    parser.add_argument("--run-url", default="")
    parser.add_argument("--webhook-url", default="", help="Optional Slack-compatible HTTPS webhook")
    parser.add_argument("--notify-on-empty", action="store_true")
    args = parser.parse_args()

    report = load_report(args.report)
    markdown = build_markdown(report, repo=args.repo, run_url=args.run_url)
    payload = build_webhook_payload(report, repo=args.repo, run_url=args.run_url)
    args.md_out.parent.mkdir(parents=True, exist_ok=True)
    args.md_out.write_text(markdown, encoding="utf-8")
    args.payload_out.parent.mkdir(parents=True, exist_ok=True)
    args.payload_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    fails = _findings(report, "FAIL")
    warns = _findings(report, "WARN")
    webhook_url = args.webhook_url or os.environ.get("QUARANTINE_WEBHOOK_URL", "")
    if webhook_url and (fails or warns or args.notify_on_empty):
        post_webhook(webhook_url, payload)
        print("Webhook payload posted.")
    elif webhook_url:
        print("No FAIL/WARN findings; skipped webhook POST.")
    sys.stdout.write(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

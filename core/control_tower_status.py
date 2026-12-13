"""Deterministic, read-only GitHub Loop status for the Control Tower."""
from __future__ import annotations

import os
from typing import Any, Callable

import httpx

_STATUS_COMMANDS = {
    "統括ai 状況確認",
    "統括aiの状況確認",
    "統括ai ステータス",
    "統括ai 状況",
    "分散loop 状況確認",
    "分散ループ 状況確認",
}
_WORKFLOWS = (
    ("30分Scheduler", "distributed-loop-v3-30m-scheduler.yml"),
    ("開発Loop", "distributed-autonomous-loop.yml"),
    ("Recovery AI", "distributed-loop-auto-recovery.yml"),
)


def is_control_tower_status_command(message: str) -> bool:
    normalized = " ".join(str(message or "").strip().casefold().split())
    return normalized in _STATUS_COMMANDS


def build_control_tower_status_reply(
    repository: str,
    token: str = "",
    *,
    get_json: Callable[..., Any] | None = None,
) -> str:
    """Report independent latest workflow observations; never infer task PASS."""
    repository = str(repository or "").strip()
    if not repository or "/" not in repository:
        return _unavailable("GitHubリポジトリ設定が不正です")

    getter = get_json or _get_json
    lines = [
        "【GitHub Loop Control Tower】",
        f"対象リポジトリ: {repository}",
    ]
    for label, workflow in _WORKFLOWS:
        url = (
            f"https://api.github.com/repos/{repository}/actions/workflows/"
            f"{workflow}/runs?branch=main&per_page=1"
        )
        try:
            payload = getter(url, token=token)
            runs = payload.get("workflow_runs", []) if isinstance(payload, dict) else []
            run = runs[0] if runs and isinstance(runs[0], dict) else None
        except Exception:
            run = None

        if run is None:
            lines.append(f"{label}: UNKNOWN（最新実行を取得できません）")
            continue

        status = str(run.get("status") or "unknown").lower()
        conclusion = str(run.get("conclusion") or "").lower()
        if status != "completed":
            state = f"RUNNING（{status}）"
        elif conclusion == "success":
            state = "WORKFLOW_SUCCESS（タスクPASSは未確認）"
        elif conclusion:
            state = f"FAIL（{conclusion}）"
        else:
            state = "UNKNOWN（完了判定なし）"

        lines.extend([
            f"{label}: {state}",
            f"  Run: #{run.get('run_number', '不明')} / ID={run.get('id', '不明')}",
            f"  開始: {run.get('created_at') or '未取得'}",
            f"  SHA: {str(run.get('head_sha') or '未取得')[:12]}",
            f"  URL: {run.get('html_url') or '未取得'}",
        ])

    patch_setting = os.environ.get("AUTO_APPLY_PATCH", "false").strip().lower()
    deploy_setting = os.environ.get("AUTO_DEPLOY", "false").strip().lower()
    lines.extend([
        "REA／タスク単位のPASS: この概要APIだけでは未確認",
        f"自動パッチ適用: {'有効' if patch_setting in {'1', 'true', 'yes', 'on'} else '無効'}",
        f"自動デプロイ: {'有効' if deploy_setting in {'1', 'true', 'yes', 'on'} else '無効'}",
        "判定: 読み取り専用。実行・承認・HOLD解除・マージ・デプロイは行いません。",
    ])
    return "\n".join(lines)


def _get_json(url: str, *, token: str = "") -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = httpx.get(url, headers=headers, timeout=5.0)
    response.raise_for_status()
    return response.json()


def _unavailable(reason: str) -> str:
    return (
        "【GitHub Loop Control Tower】\n"
        f"状態取得不可: {reason}\n"
        "成功・正常とは判定しません。実行・マージ・デプロイは行いません。"
    )

"""Deterministic, read-only GitHub Loop status for the Control Tower."""
from __future__ import annotations

import io
import os
import zipfile
from typing import Any, Callable

import httpx

from core.control_tower_evidence import correlate_loop_evidence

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
    get_artifact_files: Callable[..., dict[str, str]] | None = None,
) -> str:
    """Report workflow observations and exact scheduler-to-child evidence correlation."""
    repository = str(repository or "").strip()
    if not repository or "/" not in repository:
        return _unavailable("GitHubリポジトリ設定が不正です")

    getter = get_json or _get_json
    artifact_getter = get_artifact_files
    if artifact_getter is None and get_json is None:
        artifact_getter = _get_artifact_files

    lines = [
        "【GitHub Loop Control Tower】",
        f"対象リポジトリ: {repository}",
    ]
    observed: dict[str, dict[str, Any]] = {}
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
        observed[label] = run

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

    scheduler = observed.get("30分Scheduler")
    if scheduler is None:
        lines.append("実行連鎖: UNKNOWN（Scheduler実行が未取得）")
    elif artifact_getter is None:
        lines.append("実行連鎖: UNKNOWN（証跡取得機能が未設定）")
    else:
        try:
            scheduler_id = scheduler.get("id")
            if type(scheduler_id) is not int:
                raise ValueError("scheduler_run_id_invalid")
            scheduler_artifacts = artifact_getter(
                repository, scheduler_id, f"scheduler-decision-{scheduler_id}-", token=token
            )
            decision_text = scheduler_artifacts.get("scheduler-decision.json") or next(
                value for name, value in scheduler_artifacts.items()
                if name.endswith(".json") and name.startswith(f"scheduler-decision-{scheduler_id}-")
            )
            import json
            decision = json.loads(decision_text)
            child_id = decision.get("child_loop_run_id")
            if isinstance(child_id, str) and child_id.isascii() and child_id.isdecimal() and not child_id.startswith("0"):
                child_id = int(child_id)
            if type(child_id) is not int:
                chain = correlate_loop_evidence(
                    scheduler, scheduler_artifacts, None, None, repository=repository
                )
            else:
                child_run = getter(
                    f"https://api.github.com/repos/{repository}/actions/runs/{child_id}",
                    token=token,
                )
                child_attempt = child_run.get("run_attempt") if isinstance(child_run, dict) else None
                if type(child_attempt) is not int or child_attempt < 1:
                    raise ValueError("child_run_attempt_invalid")
                child_artifacts = artifact_getter(
                    repository, child_id, f"minimal-autonomous-loop-{child_id}-{child_attempt}", token=token
                )
                recovery_payload = getter(
                    "https://api.github.com/repos/"
                    f"{repository}/actions/workflows/distributed-loop-auto-recovery.yml/"
                    "runs?branch=main&per_page=100",
                    token=token,
                )
                recovery_runs = (
                    recovery_payload.get("workflow_runs", [])
                    if isinstance(recovery_payload, dict) else []
                )
                chain = correlate_loop_evidence(
                    scheduler, scheduler_artifacts, child_run, child_artifacts,
                    recovery_runs, repository=repository,
                )
            lines.extend([
                f"実行連鎖: {chain['status']}（{chain['reason']}）",
                f"  Scheduler Run: {chain.get('scheduler_run_id')}",
                f"  子Loop Run: {chain.get('child_run_id') or '未確認'}",
                f"  Task: {chain.get('task_id') or '未確認'} / {chain.get('task_status')}",
                f"  Recovery AI: {chain.get('recovery_status')}",
                f"  独立REA: {chain.get('rea_status')}",
            ])
        except Exception as exc:
            lines.append(
                "実行連鎖: UNKNOWN（証跡取得・照合失敗: "
                + type(exc).__name__ + "）"
            )

    patch_setting = os.environ.get("AUTO_APPLY_PATCH", "false").strip().lower()
    deploy_setting = os.environ.get("AUTO_DEPLOY", "false").strip().lower()
    lines.extend([
        f"自動パッチ適用: {'有効' if patch_setting in {'1', 'true', 'yes', 'on'} else '無効'}",
        f"自動デプロイ: {'有効' if deploy_setting in {'1', 'true', 'yes', 'on'} else '無効'}",
        "判定: 読み取り専用。実行・承認・HOLD解除・マージ・デプロイは行いません。",
    ])
    return "\n".join(lines)


def _headers(token: str) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _get_json(url: str, *, token: str = "") -> Any:
    response = httpx.get(url, headers=_headers(token), timeout=8.0)
    response.raise_for_status()
    return response.json()


def _get_artifact_files(
    repository: str,
    run_id: int,
    name_prefix: str,
    *,
    token: str = "",
) -> dict[str, str]:
    """Download one exact run artifact and expose only its text members."""
    base = f"https://api.github.com/repos/{repository}"
    metadata = _get_json(f"{base}/actions/runs/{run_id}/artifacts?per_page=100", token=token)
    artifacts = metadata.get("artifacts", []) if isinstance(metadata, dict) else []
    matches = [
        item for item in artifacts
        if isinstance(item, dict)
        and (
            item.get("name") == name_prefix
            if name_prefix.startswith("minimal-autonomous-loop-")
            else item.get("name", "").startswith(name_prefix)
        )
        and item.get("expired") is False
    ]
    if len(matches) != 1 or type(matches[0].get("id")) is not int:
        raise ValueError("artifact_missing_expired_or_ambiguous")
    response = httpx.get(
        f"{base}/actions/artifacts/{matches[0]['id']}/zip",
        headers=_headers(token),
        timeout=20.0,
        follow_redirects=True,
    )
    response.raise_for_status()
    files: dict[str, str] = {"__artifact_name__": str(matches[0].get("name", ""))}
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        for member in archive.infolist():
            if member.is_dir():
                continue
            name = member.filename.rsplit("/", 1)[-1]
            if name.endswith((".json", ".jsonl", ".txt")):
                files[name] = archive.read(member).decode("utf-8")
    return files


def _unavailable(reason: str) -> str:
    return (
        "【GitHub Loop Control Tower】\n"
        f"状態取得不可: {reason}\n"
        "成功・正常とは判定しません。実行・マージ・デプロイは行いません。"
    )

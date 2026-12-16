"""Owner-authenticated LINE bridge for bounded OpenCode repair commands."""
from __future__ import annotations

import logging
import re
import uuid

import httpx

logger = logging.getLogger(__name__)
_COMMAND = re.compile(r"^/(?:opencode|oc)\s+(fix|status)(?:\s+(.*))?$", re.IGNORECASE | re.DOTALL)
_ISSUE_NUMBER = re.compile(r"^#?([1-9][0-9]{0,7})$")
_FILE_LIST = re.compile(r"^--files=([A-Za-z0-9_./,-]+)$")
_MAX_BODY = 2000


def parse_opencode_line_command(message: str):
    """Parse only the deliberately small LINE-to-OpenCode command grammar."""
    text = str(message or "").strip()
    match = _COMMAND.fullmatch(text)
    if not match:
        return None
    action = match.group(1).lower()
    args = (match.group(2) or "").strip()
    if action == "status":
        return {"action": "status"} if not args else None
    parts = args.split(maxsplit=2)
    if len(parts) != 3 or not _ISSUE_NUMBER.fullmatch(parts[0]):
        return None
    files_match = _FILE_LIST.fullmatch(parts[1])
    if not files_match:
        return None
    paths = files_match.group(1).split(",")
    if not paths or len(paths) > 8 or len(set(paths)) != len(paths):
        return None
    for path in paths:
        if (path.startswith("/") or ".." in path.split("/") or "\\" in path
                or not (path == "app.py" or path.startswith(("core/", "scripts/", "tests/")))
                or not path.endswith(".py")
                or any(token in path.lower() for token in (
                    "approval", "auth", "billing", "dispatch", "execution",
                    "safety", "policy", "gate", "gateway", "deploy",
                    "workflow", "opencode", "secret",
                ))):
            return None
    task = parts[2].strip()
    if not task or len(task.encode("utf-8")) > _MAX_BODY:
        return None
    return {
        "action": "fix",
        "number": int(parts[0].lstrip("#")),
        "files": paths,
        "task": task,
    }


def handle_opencode_line_command(
    message: str,
    *,
    user_id: str,
    token: str,
    repository: str,
    owner_user_id: str,
):
    """Return None for ordinary chat; otherwise authorize and dispatch a GitHub comment."""
    command = parse_opencode_line_command(message)
    if command is None:
        if str(message or "").strip().lower().startswith(("/opencode", "/oc")):
            return "OpenCodeコマンド形式が不正です。\n" \
                   "修正: /opencode fix #ISSUE --files=tests/example.py 修正内容\n" \
                   "状態: /opencode status"
        return None

    configured_owner = str(owner_user_id or "").strip()
    if not configured_owner or str(user_id) != configured_owner:
        return "OpenCode操作は登録済み管理者LINEアカウントのみ利用できます。"
    if not token or not repository or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        return "OpenCode連携設定が不足しています。操作は実行していません。"
    if command["action"] == "status":
        return "OpenCode連携: LINE管理者認証は有効です。GitHub Actionsの実行状態は「Loop状態」コマンドで確認してください。"

    request_id = uuid.uuid4().hex[:12]
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    base = f"https://api.github.com/repos/{repository}"
    try:
        identity = httpx.get("https://api.github.com/user", headers=headers, timeout=8.0)
        if identity.status_code != 200 or identity.json().get("login") != repository.split("/", 1)[0]:
            return "GitHub Tokenの利用者がリポジトリ所有者と一致しません。操作は実行していません。"
        number = command["number"]
        issue = httpx.get(f"{base}/issues/{number}", headers=headers, timeout=8.0)
        if issue.status_code != 200:
            return f"GitHub Issue/PR #{number} を確認できません（HTTP {issue.status_code}）。"
        issue_data = issue.json()
        if issue_data.get("pull_request"):
            return "修正指示の対象にはIssue番号を指定してください。PRへの直接修正は受け付けません。"
        if issue_data.get("state") != "open":
            return f"#{number} はOpenではありません。操作は実行していません。"
        body = f"/opencode fix --files={','.join(command['files'])} {command['task']}"
        response = httpx.post(
            f"{base}/issues/{number}/comments",
            json={"body": body},
            headers=headers,
            timeout=8.0,
        )
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        logger.warning("opencode_line request_id=%s network_error=%s", request_id, type(exc).__name__)
        return f"GitHubへの接続を確認できませんでした。実行状態は未確認です（受付ID: {request_id}）。"
    except (ValueError, TypeError) as exc:
        logger.warning("opencode_line request_id=%s response_error=%s", request_id, type(exc).__name__)
        return f"GitHub応答を検証できませんでした。操作は実行していません（受付ID: {request_id}）。"

    if response.status_code != 201:
        logger.warning("opencode_line request_id=%s github_status=%s", request_id, response.status_code)
        return f"GitHubコマンド登録に失敗しました（HTTP {response.status_code}、受付ID: {request_id}）。"
    try:
        response_data = response.json()
        author = response_data.get("user", {}).get("login")
    except (ValueError, TypeError, AttributeError):
        logger.warning("opencode_line request_id=%s created_comment_response_unreadable", request_id)
        return (
            "GitHubはコメント作成成功を返しましたが、応答を検証できませんでした。"
            f"受付状態をGitHubで確認してください（受付ID: {request_id}）。"
        )
    if author != repository.split("/", 1)[0]:
        return "コメントは登録されましたが、所有者本人として認証されませんでした。Actionsは起動しません。"
    return f"修正コマンドをGitHubに登録しました。\n対象: #{number}\n受付ID: {request_id}\n実行状況はGitHub Actionsで追跡します。"

"""Shared GitHub-backed emergency stop for LINE and PC operators.

The dedicated ref is the single source of truth:
refs/heads/control-tower-emergency-stop
Creating it stops runners; deleting it only clears the stop and never starts work.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

STOP_REF = "refs/heads/control-tower-emergency-stop"
API_VERSION = "2022-11-28"


def _request(method: str, repository: str, token: str, path: str, payload: dict | None = None):
    if not token:
        raise RuntimeError("missing_github_token")
    url = f"https://api.github.com/repos/{repository}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "line-bot-emergency-stop",
            "Content-Type": "application/json",
        },
    )
    # Retry only transient transport/server failures. Authentication errors,
    # missing refs, and every other ambiguous response remain fail-closed.
    retryable_http = {408, 429, 500, 502, 503, 504}
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=8) as response:
                raw = response.read()
                return response.status, json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return 404, {}
            if exc.code == 422:
                return 422, {}
            if exc.code in retryable_http and attempt < 2:
                time.sleep(2 * (4 ** attempt))
                continue
            raise RuntimeError(f"github_http_{exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt < 2:
                time.sleep(2 * (4 ** attempt))
                continue
            raise RuntimeError(f"github_request_{type(exc).__name__}") from exc
        except Exception as exc:
            raise RuntimeError(f"github_request_{type(exc).__name__}") from exc
    raise RuntimeError("github_request_retries_exhausted")


def get_status(repository: str, token: str) -> bool:
    # GitHub may return 404 for a missing repository or an inaccessible private
    # repository as well as for a missing ref. Confirm repository visibility
    # first; only a 404 from the ref endpoint after that confirmation means
    # the STOP marker is absent. Any ambiguity blocks execution.
    repository_status, repository_data = _request("GET", repository, token, "")
    if repository_status != 200 or not isinstance(repository_data, dict):
        raise RuntimeError("repository_access_unconfirmed")
    if repository_data.get("full_name", "").casefold() != repository.casefold():
        raise RuntimeError("repository_identity_mismatch")

    status, payload = _request("GET", repository, token, "/git/ref/heads/control-tower-emergency-stop")
    if status == 404:
        return False
    if status == 200 and payload.get("ref") == STOP_REF:
        return True
    raise RuntimeError("stop_status_unconfirmed")

_SAFE_STOP_DIAGNOSTIC_CODES = frozenset({
    "missing_github_token",
    "repository_access_unconfirmed",
    "repository_identity_mismatch",
    "stop_status_unconfirmed",
    "github_http_401",
    "github_http_403",
    "github_http_408",
    "github_http_429",
    "github_http_500",
    "github_http_502",
    "github_http_503",
    "github_http_504",
    "github_request_URLError",
    "github_request_TimeoutError",
    "github_request_OSError",
    "github_request_retries_exhausted",
})


def get_status_with_diagnostic(repository: str, token: str) -> tuple[bool, str | None]:
    """Return (blocked, safe_error_code); uncertainty always remains blocked.

    Only an allowlisted diagnostic code is exposed. Tokens, response bodies,
    request URLs, and arbitrary exception messages are never returned.
    """
    try:
        return get_status(repository, token), None
    except RuntimeError as exc:
        code = str(exc)
        return True, code if code in _SAFE_STOP_DIAGNOSTIC_CODES else "stop_status_unconfirmed"


def activate_stop(repository: str, token: str) -> str:
    status, main_ref = _request("GET", repository, token, "/git/ref/heads/main")
    if status != 200 or not isinstance(main_ref.get("object"), dict):
        raise RuntimeError("main_sha_unavailable")
    sha = main_ref["object"].get("sha")
    if not isinstance(sha, str) or len(sha) != 40:
        raise RuntimeError("main_sha_invalid")
    status, payload = _request(
        "POST", repository, token, "/git/refs",
        {"ref": STOP_REF, "sha": sha},
    )
    if status == 422:
        return "ALREADY_STOPPED"
    if status != 201 or payload.get("ref") != STOP_REF:
        raise RuntimeError("stop_activation_unconfirmed")
    return "STOPPED"


def clear_stop(repository: str, token: str) -> str:
    status, _ = _request("DELETE", repository, token, "/git/refs/heads/control-tower-emergency-stop")
    if status == 404:
        return "ALREADY_RUNNING"
    if status != 204:
        raise RuntimeError("stop_clear_unconfirmed")
    return "CLEARED"


def local_stop_active(root=None) -> bool:
    """Fail closed when the local emergency stop is set or cannot be inspected."""
    from pathlib import Path
    root_path = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    if os.environ.get("CONTROL_TOWER_KILL_SWITCH", "").strip().casefold() in {"1", "true", "yes", "on"}:
        return True
    configured = os.environ.get("AUTONOMOUS_STOP_FILE", "").strip()
    candidates = [Path(configured)] if configured else []
    candidates.extend((root_path / ".autonomous-loop.stop", Path("/tmp/line-bot-autonomous-loop.stop")))
    for candidate in candidates:
        try:
            # lstat treats even a dangling symlink as an active STOP marker.
            candidate.lstat()
            return True
        except FileNotFoundError:
            continue
        except OSError:
            # Permission, I/O, and path-resolution failures are unverified STOP.
            return True
    return False


def handle_line_command(message: str, user_id: str, token: str, repository: str) -> str | None:
    command = str(message or "").strip().casefold()
    commands = {
        "緊急stop": "stop", "緊急停止": "stop", "emergency stop": "stop",
        "stop状態": "status", "stop状態確認": "status", "停止状態": "status",
        "緊急stop解除": "resume", "緊急停止解除": "resume",
    }
    action = commands.get(command)
    if action is None:
        return None
    allowed = {item.strip() for item in os.environ.get("DEV_ALLOWED_USER_IDS", "").split(",") if item.strip()}
    if not user_id or user_id not in allowed:
        return "緊急STOP操作は許可されていません。"
    try:
        if action == "stop":
            result = activate_stop(repository, token)
            return "🛑 緊急STOPを有効化しました。実行中の自動Loopは停止信号を検知して中断し、新規実行・書き込みを禁止します。" if result == "STOPPED" else "🛑 緊急STOPは既に有効です。"
        if action == "status":
            return "🛑 緊急STOP中です。自動実行は禁止されています。" if get_status(repository, token) else "緊急STOPは解除状態です。"
        result = clear_stop(repository, token)
        return "緊急STOPを解除しました。自動実行は再開しません。次回は新しい承認が必要です。" if result == "CLEARED" else "緊急STOPは既に解除されています。"
    except RuntimeError as exc:
        return f"緊急STOP状態を確定できませんでした。安全のため実行は停止扱いです（{exc}）。"


def _cli_token() -> str:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return token
    try:
        result = subprocess.run(
            ["gh", "auth", "token"], check=True, capture_output=True, text=True, timeout=5
        )
        return result.stdout.strip()
    except Exception:
        return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Control the shared LINE/PC emergency stop.")
    parser.add_argument("action", choices=("stop", "status", "resume"))
    parser.add_argument("--repo", default=os.environ.get("AI_REPORT_GITHUB_REPO", "nonkun12/line-bot"))
    args = parser.parse_args(argv)
    token = _cli_token()
    try:
        if args.action == "stop":
            result = activate_stop(args.repo, token)
            print("🛑 STOPPED" if result == "STOPPED" else "🛑 ALREADY_STOPPED")
        elif args.action == "status":
            print("STOPPED" if get_status(args.repo, token) else "RUNNING")
        else:
            result = clear_stop(args.repo, token)
            print("STOP CLEARED; execution does not auto-resume" if result == "CLEARED" else "ALREADY_RUNNING")
        return 0
    except RuntimeError as exc:
        print(f"BLOCKED: stop state unconfirmed ({exc})", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

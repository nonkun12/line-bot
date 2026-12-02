"""Build a new application in its own GitHub repository.

This worker never writes generated source into the AI Secretary repository.
The model proposes files; the worker validates paths, creates the target repo,
checks out its own workspace, runs tests, pushes a branch, and opens a PR.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath
from urllib import request as urlrequest
from urllib.error import HTTPError

from groq import Groq

MODEL = os.environ.get("DEV_AI_MODEL", "openai/gpt-oss-20b")
MAX_FILES = 12
MAX_FILE_CHARS = 12000
MAX_TOTAL_CHARS = 50000
MAX_REPAIR_ATTEMPTS = 2
REQUIRED_PROJECT_FILES = {"README.md", "requirements.txt"}
REQUIRED_TEST_PREFIX = "tests/"
REQUIRED_ENTRYPOINT = "run.py"
MAX_REQUIREMENT_LENGTH = 3000
ALLOWED_SUFFIXES = {".py", ".md", ".html", ".css", ".js", ".json", ".txt"}
FORBIDDEN_NAMES = {".env", ".env.local", ".env.production", "Dockerfile", "render.yaml"}


def run(
    cmd: list[str],
    cwd: Path,
    *,
    timeout: int = 900,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=timeout, env=env)


def isolated_test_environment() -> dict[str, str]:
    """Keep credentials and CI control variables away from generated code."""
    allowed = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "WINDIR")
    env = {key: os.environ[key] for key in allowed if os.environ.get(key)}
    env.update({
        "PYTHONNOUSERSITE": "1",
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
    })
    return env


def github_api(path: str, token: str, *, method: str = "GET", payload: dict | None = None) -> dict:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urlrequest.Request(
        f"https://api.github.com{path}",
        data=body,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
        method=method,
    )
    try:
        with urlrequest.urlopen(req, timeout=30) as response:
            raw = response.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {}
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"GitHub API HTTP {exc.code}: {raw[:1000]}") from exc


def parse_json(text: str) -> dict:
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("AI response is empty")
    decoder = json.JSONDecoder()
    try:
        value, _ = decoder.raw_decode(clean)
        if isinstance(value, dict):
            return value
    except json.JSONDecodeError:
        pass
    for index, char in enumerate(clean):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(clean[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("AI response does not contain a JSON object")


def slugify(value: str) -> str:
    text = str(value or "").lower()
    replacements = {
        "todo": "ai-todo-app",
        "to-do": "ai-todo-app",
        "タスク": "ai-task-app",
        "家計簿": "ai-household-app",
        "顧客": "ai-customer-app",
    }
    for needle, replacement in replacements.items():
        if needle in text:
            return replacement
    slug = re.sub(r"[^a-z0-9-]+", "-", text).strip("-")
    return slug[:45] or "ai-generated-app"


def normalize_repo_name(value: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9._-]+", "-", str(value or "").strip()).strip("-.")
    if not name:
        return "ai-generated-app"
    return name[:70]


def safe_relative_path(path: object) -> bool:
    if not isinstance(path, str) or not path.strip():
        return False
    normalized = path.replace("\\", "/").strip()
    if normalized.startswith("/"):
        return False
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or ".." in pure.parts:
        return False
    if any(part.startswith(".") for part in pure.parts):
        return False
    if normalized in FORBIDDEN_NAMES or pure.name in FORBIDDEN_NAMES:
        return False
    return pure.suffix.lower() in ALLOWED_SUFFIXES


def validate_files(files: object) -> tuple[bool, str, list[dict[str, str]]]:
    if not isinstance(files, list) or not files:
        return False, "files must be a non-empty list", []
    if len(files) > MAX_FILES:
        return False, f"file count exceeds {MAX_FILES}", []
    total = 0
    seen: set[str] = set()
    cleaned: list[dict[str, str]] = []
    for item in files:
        if not isinstance(item, dict):
            return False, "file entry must be an object", []
        path = item.get("path")
        content = item.get("content")
        if not safe_relative_path(path):
            return False, f"unsafe path: {path}", []
        normalized = str(path).replace("\\", "/").strip()
        if normalized in seen:
            return False, f"duplicate path: {normalized}", []
        if not isinstance(content, str) or not content:
            return False, f"empty content: {normalized}", []
        if len(content) > MAX_FILE_CHARS:
            return False, f"file too large: {normalized}", []
        seen.add(normalized)
        total += len(content)
        cleaned.append({"path": normalized, "content": content})
    if total > MAX_TOTAL_CHARS:
        return False, f"total generated size exceeds {MAX_TOTAL_CHARS}", []
    paths = {item["path"] for item in cleaned}
    missing = sorted(REQUIRED_PROJECT_FILES - paths)
    if missing:
        return False, f"required project files missing: {', '.join(missing)}", []
    test_files = [p for p in paths if p.startswith(REQUIRED_TEST_PREFIX) and p.endswith(".py")]
    if not test_files:
        return False, "at least one pytest file under tests/ is required", []
    executable_files = [p for p in paths if p.endswith(".py") and not p.startswith(REQUIRED_TEST_PREFIX)]
    if not executable_files:
        return False, "at least one application Python source file is required", []
    if REQUIRED_ENTRYPOINT not in paths:
        return False, "run.py entrypoint is required so the user has one file to execute", []
    return True, "ok", cleaned


def compact_failure_context(output: str, *, max_chars: int = 3200) -> str:
    """Keep actionable test diagnostics small enough for repair requests."""
    lines = str(output or "").splitlines()
    markers = ("ERROR", "FAILED", "E   ", "AttributeError:", "ImportError:",
               "ModuleNotFoundError:", "AssertionError:", "Traceback", "short test summary")
    selected = [line for line in lines if any(marker in line for marker in markers)]
    if not selected:
        selected = lines[-20:]
    return "\n".join(selected[-35:])[-max_chars:]


def find_flask3_incompatibilities(workspace: Path) -> list[str]:
    """Reject removed Flask lifecycle hooks before executing generated code."""
    findings: list[str] = []
    deprecated = {"before_first_request", "before_app_first_request"}
    for source in sorted(workspace.rglob("*.py")):
        try:
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
        except (OSError, UnicodeError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in deprecated:
                findings.append(f"{source.relative_to(workspace)}:{node.lineno}: {node.attr}")
    return findings


def ask(client: Groq, requirement: str, repair: str = "") -> dict:
    system = (
        "Generate a small production-quality Python web application. Return JSON only. "
        'Schema: {"project_slug":"safe-repository-name","summary":"short summary",'
        '"files":[{"path":"relative/file.py","content":"full file content"}]}. '
        "Include pytest tests, README.md, requirements.txt, and run.py. "
        "For Flask, target Flask 3.x: NEVER use before_first_request or before_app_first_request. "
        "Initialize SQLite/schema inside create_app with app.app_context() and explicit init_db(). "
        "Prefer Python sqlite3 over Flask-SQLAlchemy unless ORM is essential. "
        "Never emit secrets, credentials, CI workflows, deployment config, shell scripts, subprocess, or os.system. "
        "Use only relative paths and .py, .md, .html, .css, .js, .json, or .txt files."
    )
    user = f"Requirement:\n{requirement}\n"
    if repair:
        user += (
            "\nRepair using these concise diagnostics. Return the COMPLETE corrected file set as valid JSON.\n"
            f"{compact_failure_context(repair)}\n"
        )
    response = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.0,
        max_tokens=4000,
    )
    return parse_json(response.choices[0].message.content or "")


def create_repository(token: str, owner: str, name: str, description: str) -> str:
    # Reuse an existing repository so repeated LINE requests and workflow
    # retries are idempotent instead of failing on GitHub's duplicate-name 422.
    try:
        existing = github_api(f"/repos/{owner}/{name}", token)
    except RuntimeError as exc:
        if "GitHub API HTTP 404:" not in str(exc):
            raise
        existing = None
    if existing:
        returned_owner = existing.get("owner", {}).get("login", owner)
        return f"{returned_owner}/{existing['name']}"

    try:
        result = github_api(
            "/user/repos",
            token,
            method="POST",
            payload={
                "name": name,
                "description": description[:250],
                "private": True,
                "has_issues": True,
                "has_projects": False,
                "has_wiki": False,
                "auto_init": False,
            },
        )
    except RuntimeError as exc:
        # A concurrent run may create the same repository between the GET and
        # POST. Re-read once and reuse it instead of producing a false failure.
        message = str(exc)
        if "GitHub API HTTP 422:" not in message or "already exists on this account" not in message:
            raise
        existing = github_api(f"/repos/{owner}/{name}", token)
        returned_owner = existing.get("owner", {}).get("login", owner)
        return f"{returned_owner}/{existing['name']}"

    returned_owner = result.get("owner", {}).get("login", owner)
    return f"{returned_owner}/{result['name']}"


def clone_repo(repo: str, token: str, workspace: Path, workdir: Path) -> None:
    result = run(
        ["git", "clone", f"https://x-access-token:{token}@github.com/{repo}.git", str(workspace)],
        workdir,
        timeout=180,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git clone failed: {result.stderr[-2000:]}")


def write_files(workspace: Path, files: list[dict[str, str]], *, replace_existing: bool = False) -> list[str]:
    written: list[str] = []
    for item in files:
        target = workspace / item["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not replace_existing:
            raise RuntimeError(f"refusing to overwrite repository file: {item['path']}")
        target.write_text(item["content"], encoding="utf-8")
        written.append(item["path"])
    return written


def clear_generated_files(workspace: Path, paths: set[str]) -> None:
    for path in sorted(paths, reverse=True):
        target = workspace / path
        if target.is_file():
            target.unlink()


ALLOWED_PROJECT_PACKAGES = {"flask", "flask-sqlalchemy", "sqlalchemy", "pytest"}


def parse_project_requirements(contents: str) -> tuple[list[str] | None, str]:
    """Accept only a small allowlist of ordinary PyPI packages and exact pins."""
    packages: list[str] = []
    seen: set[str] = set()
    for raw_line in contents.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)(?:==([0-9][A-Za-z0-9.!+_-]*))?", line)
        if not match:
            return None, f"unsupported requirement syntax: {line[:120]}"
        name = re.sub(r"[-_.]+", "-", match.group(1)).lower()
        if name not in ALLOWED_PROJECT_PACKAGES:
            return None, f"package is not allowlisted: {name}"
        if name in seen:
            return None, f"duplicate package requirement: {name}"
        seen.add(name)
        packages.append(f"{name}=={match.group(2)}" if match.group(2) else name)
    if "pytest" not in seen:
        packages.append("pytest")
    return packages, "ok"


def run_tests(workspace: Path) -> tuple[bool, str]:
    incompatible = find_flask3_incompatibilities(workspace)
    if incompatible:
        return False, (
            "Flask 3 compatibility check failed: removed lifecycle hooks detected. "
            "Replace with create_app initialization and explicit init_db():\n"
            + "\n".join(incompatible[:20])
        )
    requirements = workspace / "requirements.txt"
    if not requirements.is_file():
        return False, "Project dependency installation failed: requirements.txt is missing"
    try:
        raw_requirements = requirements.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return False, f"Could not read requirements.txt: {type(exc).__name__}"
    if len(raw_requirements) > MAX_REQUIREMENT_LENGTH:
        return False, "Project dependency installation failed: requirements.txt is too large"
    packages, detail = parse_project_requirements(raw_requirements)
    if packages is None:
        return False, f"Project dependency installation rejected: {detail}"

    # Generated package build hooks and tests run in a fresh venv with a
    # deliberately minimal environment; GitHub/Groq credentials are excluded.
    safe_env = isolated_test_environment()
    with tempfile.TemporaryDirectory(prefix="ai-app-test-venv-") as venv_dir:
        venv_python = Path(venv_dir) / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        create_venv = run(
            [sys.executable, "-m", "venv", venv_dir],
            workspace,
            timeout=180,
            env=safe_env,
        )
        if create_venv.returncode != 0:
            return False, f"Could not create isolated test environment:\n{create_venv.stderr[-6000:]}"
        install = run(
            [str(venv_python), "-m", "pip", "install", "--disable-pip-version-check", "--no-input", *packages],
            workspace,
            timeout=300,
            env=safe_env,
        )
        if install.returncode != 0:
            return False, f"Project dependency installation failed:\n{(install.stdout + install.stderr)[-8000:]}"
        compile_result = run(
            [str(venv_python), "-m", "compileall", "-q", "."],
            workspace,
            timeout=180,
            env=safe_env,
        )
        if compile_result.returncode != 0:
            return False, f"Compile failed:\n{compile_result.stderr[-8000:]}"
        result = run(
            [str(venv_python), "-m", "pytest", "-q"],
            workspace,
            timeout=900,
            env=safe_env,
        )
        return result.returncode == 0, (result.stdout + "\n" + result.stderr)[-12000:]


def create_pull_request(repo: str, token: str, branch: str, requirement: str, summary: str) -> str:
    payload = {
        "title": "feat: AI generated application",
        "head": branch,
        "base": "main",
        "body": (
            "## AI generated application\n\n"
            f"Requirement:\n{requirement}\n\n"
            f"Summary:\n{summary}\n\n"
            "Generated in an independent repository by the governed AI App Builder.\n"
            "Tests: PASS."
        ),
    }
    result = github_api(f"/repos/{repo}/pulls", token, method="POST", payload=payload)
    return str(result.get("html_url", ""))


def main() -> int:
    requirement = os.environ.get("APP_REQUIREMENT", "").strip()[:MAX_REQUIREMENT_LENGTH]
    token = os.environ.get("APP_GITHUB_TOKEN", "").strip()
    owner = os.environ.get("APP_GITHUB_OWNER", "nonkun12").strip() or "nonkun12"
    if not requirement:
        print("No app requirement supplied")
        return 2
    if not token:
        print("APP_GITHUB_TOKEN is not configured; refusing to create a repository")
        return 2
    try:
        client = Groq(api_key=os.environ["GROQ_API_KEY"])
        current_plan = ask(client, requirement)
    except Exception as exc:
        print(f"AI planning failed: {type(exc).__name__}: {exc}")
        return 1

    # For known product families, prefer the deterministic repository name over
    # model-proposed names so retries create the same intended project.
    fallback_slug = slugify(requirement)
    model_slug = normalize_repo_name(current_plan.get("project_slug") or "")
    requested_slug = fallback_slug if fallback_slug != "ai-generated-app" else (model_slug or fallback_slug)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,69}", requested_slug):
        print("Unsafe project slug returned by model")
        return 1
    description = str(current_plan.get("summary") or requirement)[:250]
    try:
        repo = create_repository(token, owner, requested_slug, description)
    except Exception as exc:
        print(f"Repository creation failed: {type(exc).__name__}: {exc}")
        return 1

    generated_paths: set[str] = set()
    with tempfile.TemporaryDirectory(prefix="ai-app-") as temp_dir:
        workspace = Path(temp_dir) / "repo"
        try:
            clone_repo(repo, token, workspace, Path(temp_dir))
            last_failure = ""
            for attempt in range(MAX_REPAIR_ATTEMPTS + 1):
                if attempt:
                    try:
                        current_plan = ask(client, requirement, last_failure)
                    except Exception as exc:
                        print(f"AI repair planning failed: {type(exc).__name__}: {exc}")
                        return 1
                valid, detail, files = validate_files(current_plan.get("files"))
                if not valid:
                    last_failure = (
                        "The previous model response was rejected during plan validation: "
                        f"{detail}. Return a COMPLETE replacement JSON object with a non-empty "
                        "files list containing README.md, requirements.txt, run.py, an application "
                        "Python file, and at least one tests/*.py file. Include full file contents."
                    )
                    print(f"Rejected model plan (attempt {attempt + 1}/{MAX_REPAIR_ATTEMPTS + 1}): {detail}", flush=True)
                    if attempt >= MAX_REPAIR_ATTEMPTS:
                        print("App plan validation failed after bounded repair attempts")
                        return 1
                    continue
                clear_generated_files(workspace, generated_paths)
                try:
                    written = write_files(workspace, files, replace_existing=False)
                except Exception as exc:
                    print(f"Write failed: {type(exc).__name__}: {exc}")
                    return 1
                generated_paths = set(written)
                passed, output = run_tests(workspace)
                print(output, flush=True)
                if passed:
                    summary = str(current_plan.get("summary") or description)[:2000]
                    branch = f"ai-dev/{os.environ.get('GITHUB_RUN_ID', 'manual')}-{requested_slug}"
                    for key, value in {
                        "user.name": "github-actions[bot]",
                        "user.email": "41898282+github-actions[bot]@users.noreply.github.com",
                    }.items():
                        configured = run(["git", "config", key, value], workspace, timeout=60)
                        if configured.returncode != 0:
                            print(configured.stderr[-4000:])
                            return 1
                    add = run(["git", "add", "--", *sorted(generated_paths)], workspace, timeout=60)
                    if add.returncode != 0:
                        print(add.stderr[-4000:])
                        return 1
                    commit = run(["git", "commit", "-m", "feat: generate application with AI"], workspace, timeout=60)
                    if commit.returncode != 0:
                        print(commit.stderr[-4000:])
                        return 1
                    checkout = run(["git", "switch", "-c", branch], workspace, timeout=60)
                    if checkout.returncode != 0:
                        print(checkout.stderr[-4000:])
                        return 1
                    push = run(["git", "push", "--set-upstream", "origin", branch], workspace, timeout=180)
                    if push.returncode != 0:
                        print(push.stderr[-4000:])
                        return 1
                    pr_url = create_pull_request(repo, token, branch, requirement, summary)
                    print(f"Independent repository: https://github.com/{repo}")
                    print(f"Pull request: {pr_url}")
                    print(f"Repair attempts: {attempt}")
                    return 0
                last_failure = compact_failure_context(output)
                if attempt >= MAX_REPAIR_ATTEMPTS:
                    print("App tests failed after bounded repair attempts")
                    return 1
        except Exception as exc:
            print(f"App build failed: {type(exc).__name__}: {exc}")
            return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Fail-closed process boundary for untrusted Goal Runtime workers.

The coordinator keeps credentials and authoritative state outside this boundary.
A worker receives a private local clone, a deliberately small environment, and
no host PID, mount, IPC, or network namespace.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import sysconfig
import tempfile
from pathlib import Path
from typing import Callable, Mapping, Sequence

from scripts.autonomous_test_sandbox import _parents, _runtime_directories


class WorkerSandboxError(RuntimeError):
    """A worker cannot be launched with the required isolation."""


_MINIMAL_WORKER_GIT_CONFIG = (
    "[core]\n"
    "\trepositoryformatversion = 0\n"
    "\tfilemode = true\n"
    "\tbare = false\n"
    "\tlogallrefupdates = true\n"
)


WORKER_ENV_ALLOWLIST = frozenset({
    "DEV_INSTRUCTION",
    "AUTONOMOUS_TASK_ID",
    "AUTONOMOUS_RECOVERY_PARENT_TASK_ID",
    "ORCA_RECOVERY_CHILD_ADMISSION",
    "AUTONOMOUS_ALLOWED_PATHS",
    "AUTONOMOUS_LOOP_TASK_QUEUE",
    "AUTONOMOUS_LOOP_TASK_CATALOG",
    "AUTONOMOUS_SUMMARY_PATH",
    "AUTONOMOUS_RUN_SOURCE",
    "GITHUB_SHA",
    "GITHUB_RUN_ID",
    "GITHUB_RUN_ATTEMPT",
    "GITHUB_REPOSITORY",
    "GITHUB_WORKFLOW",
    "GITHUB_WORKFLOW_REF",
    "GITHUB_EVENT_NAME",
    "GITHUB_ACTOR",
    "AUTONOMOUS_WORKER_SANDBOX",
    "SELF_IMPROVEMENT_POLICY_ENFORCED",
    "AUTONOMOUS_NO_PUBLISH_TRIAL",
    "AUTO_DEPLOY",
    "AUTO_APPLY_PATCH",
    "dispatch_allowed",
    "RSI_MODEL_PROVIDER",
    "LOCAL_MODEL_PROVIDER",
    "RSI_LOCAL_TASK_MODEL_NAME",
    "RSI_LOCAL_MODEL_NAME",
    "RSI_LOCAL_MODEL_BASE_URL",
    "RSI_LOCAL_MODEL_PROTOCOL",
    "RSI_LOCAL_MODEL_TIMEOUT",
    "RSI_LOCAL_MODEL_UNIX_SOCKET",
    "AUTONOMOUS_RUN_SOURCE",
    "LOCAL_MODEL_INFERENCE_VERIFIED",
    "FREE_ONLY_BILLING_GUARD_CONFIRMED",
})


def _worker_environment(values: Mapping[str, str] | None) -> dict[str, str]:
    result = {
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "TMP": "/tmp",
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": "/workspace/repo",
    }
    for key, value in (values or {}).items():
        if key not in WORKER_ENV_ALLOWLIST:
            raise WorkerSandboxError("worker_environment_key_not_allowlisted")
        if not isinstance(value, str) or "\x00" in value:
            raise WorkerSandboxError("worker_environment_value_invalid")
        result[key] = value
    return result


def build_worker_sandbox_command(
    staged_repository: str | Path,
    command: Sequence[str],
    *,
    environment: Mapping[str, str] | None = None,
    python: str = sys.executable,
    broker_socket_path: str | Path | None = None,
) -> list[str]:
    safe_environment = _worker_environment(environment)
    root = Path(staged_repository).resolve(strict=True)
    if not root.is_dir() or not (root / ".git").is_dir():
        raise WorkerSandboxError("worker_checkout_invalid")
    broker_socket = None
    if broker_socket_path is not None:
        broker_socket = Path(broker_socket_path)
        if not broker_socket.is_absolute() or broker_socket.is_symlink():
            raise WorkerSandboxError("worker_model_broker_socket_invalid")
        try:
            socket_stat = broker_socket.stat(follow_symlinks=False)
        except OSError:
            raise WorkerSandboxError("worker_model_broker_socket_unavailable") from None
        if not stat.S_ISSOCK(socket_stat.st_mode) or stat.S_IMODE(socket_stat.st_mode) != 0o600:
            raise WorkerSandboxError("worker_model_broker_socket_invalid")
    if not command or any(not isinstance(part, str) or not part or "\x00" in part for part in command):
        raise WorkerSandboxError("worker_command_invalid")

    bwrap, prlimit = (shutil.which(name) for name in ("bwrap", "prlimit"))
    if not bwrap or not prlimit:
        raise WorkerSandboxError("worker_sandbox_runtime_unavailable")

    runtime_dirs = _runtime_directories(python)
    interpreter = Path(python).resolve(strict=True)
    prefix = Path(sys.prefix).resolve()
    use_prefix = prefix in runtime_dirs and interpreter.is_relative_to(prefix)
    mounts: dict[str, Path] = {}
    for directory in runtime_dirs:
        if use_prefix and directory == prefix:
            mounts["/python-runtime"] = prefix
        else:
            resolved = directory.resolve()
            mounts[str(resolved)] = resolved
    if Path("/usr/bin").is_dir():
        mounts["/usr/bin"] = Path("/usr/bin").resolve()
    git_core = Path("/usr/lib/git-core")
    if git_core.is_dir():
        mounts[str(git_core)] = git_core.resolve()
    git_templates = Path("/usr/share/git-core")
    if git_templates.is_dir():
        mounts[str(git_templates)] = git_templates.resolve()

    interpreter_command = (
        str(Path("/python-runtime") / interpreter.relative_to(prefix))
        if use_prefix else str(interpreter)
    )
    # Do not elevate the coordinator for bwrap. With --unshare-user,
    # bubblewrap maps this unprivileged host UID/GID to namespace root; using
    # sudo here instead maps host root and leaves worker-created files owned
    # by root, which the coordinator cannot remove during TemporaryDirectory
    # cleanup (notably Python 3.13.18's fd-based chmod path).
    args = [
        prlimit, "--nproc=64", "--cpu=180", "--fsize=1048576",
        "--as=4294967296", "--", bwrap, "--die-with-parent", "--new-session",
        "--unshare-user", "--unshare-net", "--unshare-pid", "--unshare-ipc",
        "--unshare-uts", "--unshare-cgroup",
        # Bubblewrap maps the invoking unprivileged host UID/GID to namespace
        # root by default. Keep that mapped identity so host-owned private
        # broker sockets with mode 0600 remain accessible without host privilege.
        "--uid", "0", "--gid", "0",
        "--tmpfs", "/", "--dir", "/proc", "--proc", "/proc",
        "--dev", "/dev", "--dir", "/tmp", "--tmpfs", "/tmp",
        "--chmod", "1777", "/tmp", "--dir", "/run", "--tmpfs", "/run",
        "--dir", "/var", "--dir", "/var/run", "--tmpfs", "/var/run",
        "--dir", "/home", "--tmpfs", "/home", "--dir", "/workspace",
        "--bind", str(root), "/workspace/repo",
    ]
    destinations = sorted(mounts, key=lambda value: (len(Path(value).parts), value))
    created = {"/", "/proc", "/dev", "/tmp", "/run", "/var", "/var/run", "/home", "/workspace", "/workspace/repo"}
    for destination in destinations:
        for parent in _parents(destination):
            if parent not in created:
                args.extend(["--dir", parent])
                created.add(parent)
        if destination not in created:
            args.extend(["--dir", destination])
            created.add(destination)
    for destination in destinations:
        args.extend(["--ro-bind", str(mounts[destination]), destination])
    if Path("/usr/lib").is_dir():
        args.extend(["--symlink", "usr/lib", "/lib"])
    if Path("/usr/lib64").is_dir():
        args.extend(["--symlink", "usr/lib64", "/lib64"])
    if Path("/usr/bin").is_dir():
        args.extend(["--symlink", "usr/bin", "/bin"])

    if broker_socket is not None:
        args.extend(["--bind", str(broker_socket), "/run/gemma-model-broker.sock"])
    args.extend([
        "--chdir", "/workspace/repo", "--clearenv",
    ])
    for key, value in safe_environment.items():
        args.extend(["--setenv", key, value])
    # The user-namespace view can report a different owner for the bind-mounted
    # checkout. Trust only this fixed in-sandbox repository path, not arbitrary
    # host paths or caller-provided Git safe.directory entries.
    args.extend([
        "--setenv", "GIT_CONFIG_COUNT", "1",
        "--setenv", "GIT_CONFIG_KEY_0", "safe.directory",
        "--setenv", "GIT_CONFIG_VALUE_0", "/workspace/repo",
    ])
    library_dir_raw = sysconfig.get_config_var("LIBDIR")
    library_dir = Path(library_dir_raw).resolve() if library_dir_raw else None
    if library_dir and library_dir.is_dir():
        if use_prefix and library_dir.is_relative_to(prefix):
            library_value = str(Path("/python-runtime") / library_dir.relative_to(prefix))
        else:
            library_value = str(library_dir)
        args.extend(["--setenv", "LD_LIBRARY_PATH", library_value])
    args.extend(["--", interpreter_command, *command])
    return args


def _make_worker_checkout_writable(root: Path) -> None:
    """Ensure the private clone is writable by the mapped unprivileged worker UID."""
    for current, directories, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        current_path.chmod(0o777)
        for name in directories:
            path = current_path / name
            if not path.is_symlink():
                path.chmod(0o777)
        for name in files:
            path = current_path / name
            if not path.is_symlink():
                executable = bool(path.stat().st_mode & 0o111)
                path.chmod(0o777 if executable else 0o666)


def _worker_git_preflight_command() -> list[str]:
    """Probe repository discovery inside the exact worker namespace before execution."""
    code = (
        "import subprocess,sys; "
        "checks=[(['git','rev-parse','--show-toplevel'],'repository root'),"
        "(['git','ls-files'],'tracked file index')]; "
        "results=[]; "
        "[(results.append((label,subprocess.run(cmd,text=True,capture_output=True,"
        "timeout=15))),None) for cmd,label in checks]; "
        "failed=[(label,result) for label,result in results if result.returncode]; "
        "[(sys.stderr.write(label+' failed (exit='+str(result.returncode)+'): '+"
        "(result.stderr or result.stdout or 'no diagnostic')[-800:]+'\\n')) "
        "for label,result in failed]; "
        "status=1 if failed else (0 if results[0][1].stdout.strip()=='/workspace/repo' "
        "and results[1][1].stdout.strip() else 2); "
        "print('WORKER_GIT_PREFLIGHT_OK tracked='+str(len(results[1][1].stdout.splitlines()))) "
        "if status==0 else None; sys.exit(status)"
    )
    return ["-c", code]


def _worker_launch_failure_reason(exc: BaseException, operation: str = "unknown") -> str:
    """Return a bounded, path-redacted OS launch diagnostic."""
    error_number = getattr(exc, "errno", None)
    error_name = errno.errorcode.get(error_number, "UNKNOWN")
    filename = getattr(exc, "filename", None)
    filename2 = getattr(exc, "filename2", None)
    def safe_name(value: object) -> str:
        return Path(value).name[:80] if isinstance(value, (str, os.PathLike)) else "unknown"
    return (
        "worker_sandbox_launch_failed:operation=" + operation + ":" + type(exc).__name__
        + ":errno=" + error_name
        + ":file=" + safe_name(filename)
        + ":file2=" + safe_name(filename2)
    )


def run_sandboxed_worker(
    repository: str | Path,
    command: Sequence[str],
    *,
    environment: Mapping[str, str] | None = None,
    timeout: int = 900,
    python: str = sys.executable,
    stop_checker: Callable[[], bool] | None = None,
    patch_output: str | Path | None = None,
    broker_socket_path: str | Path | None = None,
) -> subprocess.CompletedProcess[str]:
    source = Path(repository).resolve(strict=True)
    git_marker = source / ".git"
    if (

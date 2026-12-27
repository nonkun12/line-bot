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
import uuid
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
    # This marker is set by the trusted outer sandbox builder, not caller input.
    result["AUTONOMOUS_WORKER_SANDBOX"] = "1"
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

    bwrap, prlimit, setpriv = (shutil.which(name) for name in ("bwrap", "prlimit", "setpriv"))
    if not bwrap or not prlimit or not setpriv:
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
    # The coordinator enters a pre-created private network namespace and
    # drops to the runner UID/GID before bwrap. bwrap then maps namespace root
    # to that unprivileged identity and creates the remaining namespaces.
    args = [
        prlimit, "--cpu=180", "--fsize=1048576",
        "--as=4294967296", "--", bwrap, "--die-with-parent", "--new-session",
        "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
        "--unshare-cgroup", "--uid", "0", "--gid", "0",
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
    # Set no_new_privs after bwrap drops to the runner UID, preventing setuid
    # binaries in read-only runtime mounts from regaining host privilege.
    args.extend([
        "--", setpriv, "--no-new-privs", "--",
        prlimit, "--nproc=64", "--", interpreter_command, *command,
    ])
    return args


def _network_namespace_tools() -> tuple[str, str, str, str]:
    sudo, ip, nsenter, setpriv = (
        shutil.which(name) for name in ("sudo", "ip", "nsenter", "setpriv")
    )
    if not sudo or not ip or not nsenter or not setpriv:
        raise WorkerSandboxError("worker_network_namespace_runtime_unavailable")
    return (
        str(Path(sudo).resolve()), str(Path(ip).resolve()),
        str(Path(nsenter).resolve()), str(Path(setpriv).resolve()),
    )


def _create_private_network_namespace() -> tuple[str, str, str, str, str]:
    sudo, ip, nsenter, setpriv = _network_namespace_tools()
    name = f"goal-worker-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    env = {"PATH": os.defpath, "LANG": "C"}
    try:
        created = subprocess.run(
            [sudo, "-n", ip, "netns", "add", name],
            text=True, capture_output=True, timeout=20, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        raise WorkerSandboxError("worker_network_namespace_create_failed") from None
    if created.returncode != 0:
        raise WorkerSandboxError("worker_network_namespace_create_failed")
    try:
        loopback = subprocess.run(
            [sudo, "-n", ip, "netns", "exec", name, ip, "link", "set", "lo", "up"],
            text=True, capture_output=True, timeout=20, env=env,
        )
    except (OSError, subprocess.SubprocessError):
        subprocess.run(
            [sudo, "-n", ip, "netns", "delete", name],
            text=True, capture_output=True, timeout=20, env=env,
        )
        raise WorkerSandboxError("worker_network_namespace_loopback_failed") from None
    if loopback.returncode != 0:
        subprocess.run(
            [sudo, "-n", ip, "netns", "delete", name],
            text=True, capture_output=True, timeout=20, env=env,
        )
        raise WorkerSandboxError("worker_network_namespace_loopback_failed")
    return name, sudo, ip, nsenter, setpriv


def _private_network_namespace_command(
    namespace: tuple[str, str, str, str, str], command: Sequence[str],
) -> list[str]:
    name, sudo, _ip, nsenter, setpriv = namespace
    return [
        sudo, "-n", nsenter, f"--net=/var/run/netns/{name}", "--",
        setpriv, "--reuid", str(os.getuid()), "--regid", str(os.getgid()),
        "--clear-groups", "--", *command,
    ]


def _delete_private_network_namespace(namespace: tuple[str, str, str, str, str]) -> None:
    name, sudo, ip, _nsenter, _setpriv = namespace
    try:
        result = subprocess.run(
            [sudo, "-n", ip, "netns", "delete", name],
            text=True, capture_output=True, timeout=20,
            env={"PATH": os.defpath, "LANG": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        raise WorkerSandboxError("worker_network_namespace_cleanup_failed") from None
    if result.returncode != 0:
        raise WorkerSandboxError("worker_network_namespace_cleanup_failed")


def probe_worker_sandbox(
    repository: str | Path, *, python: str = sys.executable, timeout: int = 45,
) -> dict[str, object]:
    """Probe bwrap isolation inside a coordinator-owned network namespace."""
    root = Path(repository).resolve(strict=True)
    host_pid = os.getpid()
    host_uid = os.getuid()
    host_gid = os.getgid()
    probe_name = f".worker-sandbox-probe-{host_pid}"
    probe_file = root / probe_name
    if probe_file.exists():
        raise WorkerSandboxError("worker_sandbox_probe_path_exists")
    namespace = _create_private_network_namespace()
    try:
        code = "\n".join([
            "import os, socket, subprocess",
            "from pathlib import Path",
            f"host_pid = {host_pid}",
            f"host_uid = {host_uid}",
            f"host_gid = {host_gid}",
            f"probe_name = {probe_name!r}",
            f"ip_path = {namespace[2]!r}",
            "assert os.getuid() == 0 and os.geteuid() == 0, 'worker_namespace_uid_invalid'",
            "assert os.getgid() == 0 and os.getegid() == 0, 'worker_namespace_gid_invalid'",
            "uid_map = Path('/proc/self/uid_map').read_text(encoding='utf-8').split()",
            "gid_map = Path('/proc/self/gid_map').read_text(encoding='utf-8').split()",
            "assert uid_map == ['0', str(host_uid), '1'], 'worker_uid_mapping_invalid'",
            "assert gid_map == ['0', str(host_gid), '1'], 'worker_gid_mapping_invalid'",
            "status = Path('/proc/self/status').read_text(encoding='utf-8')",
            "no_new_privs = next((line.split()[1] for line in status.splitlines() if line.startswith('NoNewPrivs:')), '0')",
            "assert no_new_privs == '1', 'worker_no_new_privs_missing'",
            "assert 0 not in os.getgroups(), 'worker_root_supplementary_group_present'",
            "try: os.setuid(1)",
            "except OSError: pass",
            "else: raise SystemExit('worker_can_change_uid_mapping')",
            "try: os.setgid(1)",
            "except OSError: pass",
            "else: raise SystemExit('worker_can_change_gid_mapping')",
            "assert not os.path.exists(f'/proc/{host_pid}'), 'host_pid_visible'",
            "assert 'GITHUB_TOKEN' not in os.environ and 'GH_TOKEN' not in os.environ, 'credential_env_visible'",
            "assert {name for _, name in socket.if_nameindex()} <= {'lo'}, 'host_network_visible'",
            "assert Path(ip_path).exists(), 'iproute2_missing_inside_sandbox'",
            "network_change = subprocess.run([ip_path, 'link', 'add', 'worker-probe0', 'type', 'dummy'], capture_output=True, text=True)",
            "assert network_change.returncode != 0 and 'Operation not permitted' in network_change.stderr, 'worker_can_modify_network_namespace'",
            "assert {name for _, name in socket.if_nameindex()} <= {'lo'}, 'worker_created_network_interface'",
            "sock = socket.socket(); sock.settimeout(1)",
            "try:",
            "    sock.connect(('1.1.1.1', 53))",
            "except OSError:",
            "    pass",
            "else:",
            "    raise SystemExit('worker_network_reachable')",
            "finally:",
            "    sock.close()",
            "Path(probe_name).write_text('worker-owned', encoding='utf-8')",
            "print('WORKER_SANDBOX_PROBE_OK')",
        ])
        command = build_worker_sandbox_command(root, ["-c", code], python=python)
        wrapped = _private_network_namespace_command(namespace, command)
        result = subprocess.run(
            wrapped, cwd=root, text=True, capture_output=True, timeout=timeout,
            env={"PATH": os.defpath, "LANG": "C"},
        )
        if result.returncode != 0 or "WORKER_SANDBOX_PROBE_OK" not in result.stdout:
            raise WorkerSandboxError("worker_sandbox_probe_failed")
        try:
            owner = probe_file.stat()
        except OSError:
            raise WorkerSandboxError("worker_sandbox_probe_file_missing") from None
        if owner.st_uid != host_uid or owner.st_gid != host_gid:
            raise WorkerSandboxError("worker_sandbox_host_ownership_invalid")
    except (OSError, subprocess.SubprocessError):
        raise WorkerSandboxError("worker_sandbox_probe_launch_failed") from None
    finally:
        if probe_file.exists():
            try:
                probe_file.unlink()
            except OSError:
                sudo = namespace[1]
                subprocess.run(
                    [sudo, "-n", "rm", "-f", "--", str(probe_file)],
                    check=False, text=True, capture_output=True, timeout=10,
                    env={"PATH": os.defpath, "LANG": "C"},
                )
        _delete_private_network_namespace(namespace)
    return {
        "status": "PASS",
        "namespace_uid": 0,
        "namespace_gid": 0,
        "namespace_root_mapped_to_runner": True,
        "host_pid_hidden": True,
        "credential_environment_hidden": True,
        "network_isolated": True,
        "network_namespace_mutation_blocked": True,
        "host_file_ownership_preserved": True,
        "worker_no_new_privs": True,
        "worker_supplementary_groups_cleared": True,
        "uid_gid_mapping_restricted_to_runner": True,
    }


def _make_worker_checkout_writable(root: Path) -> None:
    """Ensure the private clone is writable by the unprivileged runner UID."""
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
    """Verify Git, pytest, and inherited outer-worker limits without nested namespaces."""
    code = (
        "import resource,subprocess,sys,pytest; "
        "checks=[(['git','rev-parse','--show-toplevel'],'repository root'),"
        "(['git','ls-files'],'tracked file index')]; "
        "results=[]; "
        "[(results.append((label,subprocess.run(cmd,text=True,capture_output=True,"
        "timeout=15))),None) for cmd,label in checks]; "
        "failed=[(label,result) for label,result in results if result.returncode]; "
        "[(sys.stderr.write(label+' failed (exit='+str(result.returncode)+'): '+"
        "(result.stderr or result.stdout or 'no diagnostic')[-800:]+'\\n')) "
        "for label,result in failed]; "
        "limits={resource.RLIMIT_CPU:180,resource.RLIMIT_FSIZE:1048576,"
        "resource.RLIMIT_AS:4294967296,resource.RLIMIT_NPROC:64}; "
        "bad=[(key,resource.getrlimit(key)[0],limit) for key,limit in limits.items() "
        "if resource.getrlimit(key)[0]==resource.RLIM_INFINITY "
        "or resource.getrlimit(key)[0]>limit]; "
        "[(sys.stderr.write('outer resource limit missing: '+str(row)+'\\n')) for row in bad]; "
        "status=1 if failed or bad else "
        "(0 if results[0][1].stdout.strip()=='/workspace/repo' "
        "and results[1][1].stdout.strip() else 2); "
        "print('WORKER_GIT_PREFLIGHT_OK tracked='+str(len(results[1][1].stdout.splitlines())) "
        "+' pytest_runtime=PASS inherited_limits=PASS') if status==0 else None; sys.exit(status)"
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
        not source.is_dir()
        or git_marker.is_symlink()
        or not (git_marker.is_dir() or git_marker.is_file())
    ):
        raise WorkerSandboxError("worker_source_checkout_invalid")
    if type(timeout) is not int or timeout < 1 or timeout > 3600:
        raise WorkerSandboxError("worker_timeout_invalid")
    safe_environment = _worker_environment(environment)
    operation = "temporary_directory_setup"
    network_namespace = None
    try:
        with tempfile.TemporaryDirectory(prefix="goal-worker-sandbox-", dir="/tmp") as temporary:
            staging = Path(temporary)
            staging.chmod(0o755)
            checkout = staging / "repo"
            operation = "source_head_git"
            source_head = subprocess.run(
                ["git", "-C", str(source), "rev-parse", "HEAD"],
                text=True, capture_output=True, timeout=15,
                env={"PATH": os.defpath, "LANG": "C"},
            )
            if source_head.returncode or not source_head.stdout.strip():
                raise WorkerSandboxError("worker_source_head_unavailable")
            base_sha = source_head.stdout.strip()
            operation = "clone_private_checkout"
            clone = subprocess.run(
                ["git", "clone", "--quiet", "--no-hardlinks", str(source), str(checkout)],
                text=True, capture_output=True, timeout=120,
                env={"PATH": os.defpath, "LANG": "C"},
            )
            if clone.returncode:
                raise WorkerSandboxError("worker_private_checkout_failed")
            # Remove the local origin so the worker has no configured remote.
            operation = "remove_checkout_remote"
            remote = subprocess.run(
                ["git", "-C", str(checkout), "remote", "remove", "origin"],
                text=True, capture_output=True, timeout=15,
                env={"PATH": os.defpath, "LANG": "C"},
            )
            if remote.returncode:
                raise WorkerSandboxError("worker_remote_removal_failed")
            private_git_config = checkout / ".git" / "config"
            if private_git_config.is_symlink() or not private_git_config.is_file():
                raise WorkerSandboxError("worker_git_config_invalid")
            operation = "rewrite_private_git_config"
            private_git_config.write_text(_MINIMAL_WORKER_GIT_CONFIG, encoding="utf-8")
            private_git_config.chmod(0o600)
            operation = "make_checkout_writable"
            _make_worker_checkout_writable(checkout)
            operation = "build_sandbox_command"
            sandbox_command = build_worker_sandbox_command(
                checkout, command, environment=environment, python=python,
                broker_socket_path=broker_socket_path,
            )
            # Validate Git discovery under the same bwrap mounts, UID/GID, cwd,
            # PATH, and cleared environment that the worker will receive.
            preflight_command = build_worker_sandbox_command(
                checkout, _worker_git_preflight_command(), environment=environment,
                python=python, broker_socket_path=broker_socket_path,
            )
            operation = "create_private_network_namespace"
            network_namespace = _create_private_network_namespace()
            sandbox_command = _private_network_namespace_command(network_namespace, sandbox_command)
            preflight_command = _private_network_namespace_command(network_namespace, preflight_command)
            operation = "worker_git_preflight"
            preflight = subprocess.run(
                preflight_command, cwd=checkout, text=True, capture_output=True,
                timeout=45, env={"PATH": os.defpath, "LANG": "C"},
            )
            if preflight.returncode != 0 or "WORKER_GIT_PREFLIGHT_OK" not in preflight.stdout:
                detail = (preflight.stderr or preflight.stdout or "no diagnostic")
                detail = " ".join(detail.split())[-1000:]
                raise WorkerSandboxError(
                    "worker_git_preflight_failed:" + detail
                )
            # The trusted coordinator remains outside the namespace and owns
            # shared STOP credentials. It polls at a bounded rate and kills the
            # entire worker process group; only the fixed, permission-limited model broker socket is mounted.
            if stop_checker is not None:
                operation = "trusted_stop_precheck"
                try:
                    if stop_checker():
                        return subprocess.CompletedProcess(
                            [], 82, "", "worker_blocked_by_trusted_stop_supervisor",
                        )
                except Exception:
                    raise WorkerSandboxError("worker_stop_status_unverifiable") from None
            worker_stopped = False
            worker_stderr_suffix = ""
            operation = "open_worker_output_files"
            with tempfile.TemporaryFile(mode="w+b") as stdout_file, tempfile.TemporaryFile(mode="w+b") as stderr_file:
                operation = "Popen"
                process = subprocess.Popen(
                    sandbox_command, cwd=checkout,
                    stdout=stdout_file, stderr=stderr_file,
                    env={"PATH": os.defpath, "LANG": "C"},
                    start_new_session=True,
                )

                def signal_worker(signum: int) -> None:
                    try:
                        os.killpg(process.pid, signum)
                    except ProcessLookupError:
                        pass

                def read_output(handle) -> str:
                    handle.seek(0)
                    return handle.read().decode("utf-8", errors="replace")

                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    operation = "worker_poll"
                    if stop_checker is not None:
                        operation = "trusted_stop_check"
                        try:
                            stopped = bool(stop_checker())
                        except Exception:
                            operation = "killpg_SIGKILL"
                            signal_worker(signal.SIGKILL)
                            process.wait()
                            raise WorkerSandboxError("worker_stop_status_unverifiable") from None
                        if stopped:
                            operation = "killpg_SIGTERM"
                            signal_worker(signal.SIGTERM)
                            try:
                                process.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                operation = "killpg_STOP_SIGKILL"
                                signal_worker(signal.SIGKILL)
                                process.wait()
                            worker_stopped = True
                            worker_stderr_suffix = "\nworker_terminated_by_trusted_stop_supervisor"
                            break
                    if time.monotonic() >= deadline:
                        operation = "killpg_timeout_SIGTERM"
                        signal_worker(signal.SIGTERM)
                        try:
                            process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            operation = "killpg_timeout_SIGKILL"
                            signal_worker(signal.SIGKILL)
                            process.wait()
                        raise WorkerSandboxError("worker_execution_timeout")
                    time.sleep(5.0)
                operation = "read_worker_output"
                stdout, stderr = read_output(stdout_file), read_output(stderr_file)
                # Do not re-call a one-shot STOP checker after it already
                # terminated and reaped the worker; proceed to evidence export.
                if stop_checker is not None and not worker_stopped:
                    try:
                        if stop_checker():
                            worker_stopped = True
                            worker_stderr_suffix = "\nworker_terminated_by_trusted_stop_supervisor"
                    except Exception:
                        raise WorkerSandboxError("worker_stop_status_unverifiable") from None
            worker_returncode = 82 if worker_stopped else process.returncode
            stderr += worker_stderr_suffix
            operation = "validate_worker_git_metadata"
            git_dir = checkout / ".git"
            private_git_config = git_dir / "config"
            if (
                git_dir.is_symlink() or not git_dir.is_dir()
                or private_git_config.is_symlink() or not private_git_config.is_file()
            ):
                raise WorkerSandboxError("worker_git_metadata_tampered")
            # A worker can rewrite its private .git/config. Replace it before
            # host-side git reads so injected credential headers/includes or
            # external diff hooks cannot run in the trusted coordinator.
            operation = "restore_worker_git_config"
            private_git_config.write_text(_MINIMAL_WORKER_GIT_CONFIG, encoding="utf-8")
            private_git_config.chmod(0o600)
            trusted_git_env = {
                "PATH": os.defpath, "LANG": "C", "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_OPTIONAL_LOCKS": "0",
                "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0",
            }
            if patch_output is not None:
                operation = "resolve_patch_output_path"
                output = Path(patch_output).resolve()
                operation = "git_diff_binary_patch"
                diff = subprocess.run(
                    ["git", "-C", str(checkout), "-c", "core.fsmonitor=false",
                     "-c", "core.pager=cat", "diff", "--no-ext-diff", "--no-textconv",
                     "--binary", base_sha],
                    text=False, capture_output=True, timeout=30,
                    env=trusted_git_env,
                )
                if diff.returncode:
                    raise WorkerSandboxError("worker_patch_collection_failed")
                operation = "git_diff_changed_paths"
                changed = subprocess.run(
                    ["git", "-C", str(checkout), "-c", "core.fsmonitor=false",
                     "diff", "--no-ext-diff", "--no-textconv", "--name-only", base_sha],
                    text=True, capture_output=True, timeout=15,
                    env=trusted_git_env,
                )
                operation = "git_list_untracked_paths"
                untracked = subprocess.run(
                    ["git", "-C", str(checkout), "-c", "core.fsmonitor=false",
                     "ls-files", "--others", "--exclude-standard"],
                    text=True, capture_output=True, timeout=15,
                    env=trusted_git_env,
                )
                if changed.returncode or untracked.returncode or untracked.stdout.strip():
                    raise WorkerSandboxError("worker_patch_paths_unverifiable")
                patch_bytes = diff.stdout
                operation = "create_patch_output_parent"
                output.parent.mkdir(parents=True, exist_ok=True)
                operation = "write_patch_output"
                output.write_bytes(patch_bytes)
                operation = "git_rev_parse_worker_head"
                worker_head = subprocess.run(
                    ["git", "-C", str(checkout), "rev-parse", "HEAD"],
                    text=True, capture_output=True, timeout=15,
                    env=trusted_git_env,
                )
                if worker_head.returncode:
                    raise WorkerSandboxError("worker_head_sha_unavailable")
                metadata = {
                    "schema": "goal-worker-patch-v1",
                    "base_sha": base_sha,
                    "worker_head_sha": worker_head.stdout.strip(),
                    "patch_sha256": hashlib.sha256(patch_bytes).hexdigest(),
                    "changed_paths": [line for line in changed.stdout.splitlines() if line],
                    "patch_size": len(patch_bytes),
                    "worker_returncode": worker_returncode,
                }
                operation = "write_patch_metadata"
                output.with_suffix(output.suffix + ".json").write_text(
                    json.dumps(metadata, sort_keys=True) + "\n", encoding="utf-8",
                )
            if patch_output is not None:
                operation = "chmod_patch_output"
                output.chmod(0o600)
                operation = "chmod_patch_metadata"
                output.with_suffix(output.suffix + ".json").chmod(0o600)
            operation = "temporary_directory_cleanup"
            return subprocess.CompletedProcess(sandbox_command, worker_returncode, stdout, stderr)
    except WorkerSandboxError:
        raise
    except (OSError, shutil.Error, subprocess.SubprocessError) as exc:
        raise WorkerSandboxError(_worker_launch_failure_reason(exc, operation)) from None
    finally:
        if network_namespace is not None:
            _delete_private_network_namespace(network_namespace)
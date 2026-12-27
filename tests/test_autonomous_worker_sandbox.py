from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from scripts.autonomous_worker_sandbox import (
    WorkerSandboxError,
    _worker_launch_failure_reason,
    build_worker_sandbox_command,
    run_sandboxed_worker,
)


def test_worker_launch_failure_reason_includes_fixed_operation_label():
    reason = _worker_launch_failure_reason(PermissionError(1, "denied"), "Popen")
    assert "operation=Popen" in reason
    assert "PermissionError" in reason


@pytest.mark.skipif(
    not os.environ.get("REQUIRE_WORKER_SANDBOX_CI")
    and (not shutil.which("bwrap") or not shutil.which("prlimit")),
    reason="bubblewrap/prlimit unavailable outside the required worker sandbox CI job",
)
def test_real_goal_worker_sandbox_denies_host_pid_credentials_sockets_and_network(tmp_path, monkeypatch):
    import subprocess

    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "worker_marker").write_text("source", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "worker_marker"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "fixture"],
        check=True,
    )
    host_marker = repo / "host_marker"
    host_marker.write_text("host-only", encoding="utf-8")
    coordinator_pid = os.getpid()
    host_uid = os.getuid()
    host_gid = os.getgid()
    monkeypatch.setenv("WORKER_HOST_SECRET", "host-secret-must-not-cross")
    code = f"""\
import os
import socket
from pathlib import Path

assert not Path("/proc/{coordinator_pid}").exists(), "host pid visible"
assert os.getuid() == 0 and os.getgid() == 0, "worker namespace identity mismatch"
uid_map = Path("/proc/self/uid_map").read_text().split()
gid_map = Path("/proc/self/gid_map").read_text().split()
assert uid_map == ["0", "{host_uid}", "1"], "worker uid mapping mismatch"
assert gid_map == ["0", "{host_gid}", "1"], "worker gid mapping mismatch"
status = Path("/proc/self/status").read_text()
no_new_privs = next((line.split()[1] for line in status.splitlines() if line.startswith("NoNewPrivs:")), "0")
assert no_new_privs == "1", "worker no_new_privs missing"
assert 0 not in os.getgroups(), "worker root supplementary group present"
try:
    os.setuid(1)
except OSError:
    pass
else:
    raise AssertionError("worker changed uid mapping")
try:
    os.setgid(1)
except OSError:
    pass
else:
    raise AssertionError("worker changed gid mapping")
assert not os.environ.get("WORKER_HOST_SECRET"), "secret env leaked"
assert not Path("/run/docker.sock").exists(), "docker socket visible"
assert not Path("/var/run/docker.sock").exists(), "runtime socket visible"
assert all(name == "lo" for _, name in socket.if_nameindex()), "host interface visible"
sock = socket.socket()
sock.settimeout(1)
try:
    sock.connect(("1.1.1.1", 53))
except OSError:
    pass
else:
    raise AssertionError("network reachable")
finally:
    sock.close()
stat = Path("worker_marker").stat()
print("worker_identity uid=" + str(os.getuid()) + " gid=" + str(os.getgid())
      + " owner=" + str(stat.st_uid) + ":" + str(stat.st_gid)
      + " mode=" + oct(stat.st_mode & 0o777)
      + " writable=" + str(os.access("worker_marker", os.W_OK)))
Path("worker_marker").write_text("worker-write")
Path("private-worker-file").write_text("isolated")
"""
    result = run_sandboxed_worker(
        repo,
        ["-c", code],
        environment={"DEV_INSTRUCTION": "isolation probe"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert host_marker.read_text(encoding="utf-8") == "host-only"
    assert (repo / "worker_marker").read_text(encoding="utf-8") == "source"
    assert not (repo / "private-worker-file").exists()



def test_worker_git_preflight_checks_repository_root_and_tracked_index():
    from scripts.autonomous_worker_sandbox import _worker_git_preflight_command

    command = _worker_git_preflight_command()
    assert command[0] == "-c"
    assert "rev-parse" in command[1] and "'--show-toplevel'" in command[1]
    assert "'ls-files'" in command[1]
    assert "WORKER_GIT_PREFLIGHT_OK" in command[1]
    assert "pytest_runtime=PASS" in command[1]
    assert "inherited_limits=PASS" in command[1]
    assert "RLIMIT_NPROC" in command[1]
    assert "'bwrap'" not in command[1]
    assert "'sudo'" not in command[1]



def test_worker_sandbox_rejects_credentials_and_unapproved_environment_keys(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    with pytest.raises(WorkerSandboxError, match="worker_environment_key_not_allowlisted"):
        build_worker_sandbox_command(repo, ["-c", "pass"], environment={"GITHUB_TOKEN": "secret"})


def test_worker_sandbox_command_inherits_coordinator_created_network_namespace(tmp_path, monkeypatch):
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    monkeypatch.setattr(
        sandbox.shutil, "which",
        lambda name: { "bwrap": "/usr/bin/bwrap", "prlimit": "/usr/bin/prlimit", "setpriv": "/usr/bin/setpriv" }.get(name),
    )
    command = build_worker_sandbox_command(repo, ["-c", "pass"])
    assert command[0] == "/usr/bin/prlimit"
    bwrap_index = command.index("/usr/bin/bwrap")
    assert "--nproc=64" not in command[:bwrap_index]
    inner = command[command.index("--", bwrap_index) + 1:]
    assert inner[:3] == ["/usr/bin/setpriv", "--no-new-privs", "--"]
    assert inner[3:6] == ["/usr/bin/prlimit", "--nproc=64", "--"]
    assert "--unshare-user" in command
    assert "--unshare-net" not in command
    assert command[command.index("--uid") + 1] == "0"
    assert command[command.index("--gid") + 1] == "0"


def test_worker_sandbox_fails_closed_when_required_runtime_is_missing(tmp_path, monkeypatch):
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    with pytest.raises(WorkerSandboxError, match="worker_sandbox_runtime_unavailable"):
        build_worker_sandbox_command(repo, ["-c", "pass"])


def test_worker_supervisor_kills_process_group_when_trusted_stop_is_active(tmp_path, monkeypatch):
    import subprocess
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "source"
    repo.mkdir()
    (repo / ".git").mkdir()
    calls = []

    def fake_run(command, **kwargs):
        if command and command[-1] == "sandbox":
            return subprocess.CompletedProcess(command, 0, "WORKER_GIT_PREFLIGHT_OK tracked=1", "")
        if "rev-parse" in command:
            return subprocess.CompletedProcess(command, 0, "a" * 40 + "\\n", "")
        if "clone" in command:
            checkout = Path(command[-1])
            checkout.mkdir()
            (checkout / ".git").mkdir()
            (checkout / ".git" / "config").write_text(
                "[core]\\nrepositoryformatversion = 0\\nfilemode = true\\nbare = false\\n",
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    class FakeProcess:
        pid = 43210
        returncode = None
        def poll(self):
            return self.returncode
        def wait(self, timeout=None):
            self.returncode = -15
            return self.returncode

    def fake_popen(command, **kwargs):
        kwargs["stdout"].write(b"worker-started")
        kwargs["stderr"].write(b"")
        return FakeProcess()

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)
    monkeypatch.setattr(sandbox.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(sandbox, "build_worker_sandbox_command", lambda *args, **kwargs: ["sandbox"])
    monkeypatch.setattr(sandbox.os, "killpg", lambda pid, sig: calls.append((pid, sig)))

    stop_states = iter([False, True])
    result = sandbox.run_sandboxed_worker(
        repo, ["-c", "pass"], environment={"DEV_INSTRUCTION": "probe"},
        stop_checker=lambda: next(stop_states),
    )
    assert result.returncode == 82
    assert "worker_terminated_by_trusted_stop_supervisor" in result.stderr
    assert calls == [(43210, sandbox.signal.SIGTERM)]


def test_worker_supervisor_fails_closed_when_stop_status_is_unverifiable(tmp_path, monkeypatch):
    import subprocess
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "source"
    repo.mkdir()
    (repo / ".git").mkdir()
    calls = []

    def fake_run(command, **kwargs):
        if command and command[-1] == "sandbox":
            return subprocess.CompletedProcess(command, 0, "WORKER_GIT_PREFLIGHT_OK tracked=1", "")
        if "rev-parse" in command:
            return subprocess.CompletedProcess(command, 0, "a" * 40 + "\\n", "")
        if "clone" in command:
            checkout = Path(command[-1])
            checkout.mkdir()
            (checkout / ".git").mkdir()
            (checkout / ".git" / "config").write_text(
                "[core]\\nrepositoryformatversion = 0\\nfilemode = true\\nbare = false\\n",
                encoding="utf-8",
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    class FakeProcess:
        pid = 43211
        returncode = None
        def poll(self):
            return self.returncode
        def wait(self, timeout=None):
            self.returncode = -9
            return self.returncode

    def fake_popen(command, **kwargs):
        return FakeProcess()

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)
    monkeypatch.setattr(sandbox.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(sandbox, "build_worker_sandbox_command", lambda *args, **kwargs: ["sandbox"])
    monkeypatch.setattr(sandbox.os, "killpg", lambda pid, sig: calls.append((pid, sig)))

    stop_calls = iter([False, None])
    def unavailable_after_launch():
        value = next(stop_calls)
        if value is None:
            raise RuntimeError("unavailable")
        return value
    with pytest.raises(WorkerSandboxError, match="worker_stop_status_unverifiable"):
        sandbox.run_sandboxed_worker(
            repo, ["-c", "pass"], environment={"DEV_INSTRUCTION": "probe"},
            stop_checker=unavailable_after_launch,
        )
    assert calls == [(43211, sandbox.signal.SIGKILL)]


@pytest.mark.skipif(
    not os.environ.get("REQUIRE_WORKER_SANDBOX_CI")
    and (not shutil.which("bwrap") or not shutil.which("prlimit")),
    reason="required Goal worker sandbox runtime unavailable",
)
def test_real_goal_worker_sandbox_exports_only_private_worktree_patch(tmp_path):
    import json
    import subprocess

    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    (repo / "allowed.py").write_text("value = 1\\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore", "allowed.py"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "fixture"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "--local",
         "http.https://github.com/.extraheader", "AUTHORIZATION: basic host-secret-canary"],
        check=True,
    )
    worktree = tmp_path / "source-worktree"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "--detach", str(worktree), "HEAD"],
        check=True,
    )
    try:
        assert (worktree / ".git").is_file()
        patch_path = tmp_path / "worker.patch"
        observed_staging = []

        def observe_staging():
            for candidate in Path("/tmp").glob("goal-worker-sandbox-*/repo/allowed.py"):
                try:
                    cache_file = candidate.parent / "tests/__pycache__/allowed.pyc"
                    if cache_file.is_file():
                        owner = cache_file.stat()
                        observed_staging.append((candidate.parent.parent, owner.st_uid, owner.st_gid))
                except OSError:
                    continue
            return False

        result = run_sandboxed_worker(
            worktree,
            ["-c", "from pathlib import Path; config=Path('.git/config').read_text(); "
             "assert 'host-secret-canary' not in config; "
             "Path('.git/config').write_text('[http]\\\\nextraheader = worker-secret-canary\\\\n'); "
             "Path('allowed.py').write_text('value = 2'); "
             "Path('tests/__pycache__').mkdir(parents=True, exist_ok=True); "
             "import py_compile; py_compile.compile('allowed.py', cfile='tests/__pycache__/allowed.pyc')"],
            environment={"DEV_INSTRUCTION": "change one allowed test fixture"},
            patch_output=patch_path,
            stop_checker=observe_staging,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        patch = patch_path.read_bytes()
        metadata = json.loads(patch_path.with_suffix(".patch.json").read_text(encoding="utf-8"))
        assert patch
        assert b"allowed.py" in patch
        assert b"host-secret-canary" not in patch
        assert b"worker-secret-canary" not in patch
        assert "host-secret-canary" in (repo / ".git" / "config").read_text(encoding="utf-8")
        assert metadata["schema"] == "goal-worker-patch-v1"
        assert metadata["changed_paths"] == ["allowed.py"]
        assert metadata["patch_sha256"]
        assert patch_path.stat().st_mode & 0o777 == 0o600
        assert patch_path.with_suffix(".patch.json").stat().st_mode & 0o777 == 0o600
        assert (worktree / "allowed.py").read_text(encoding="utf-8") == "value = 1\\n"
        assert observed_staging
        staging_path, worker_uid, worker_gid = observed_staging[0]
        assert worker_uid == os.getuid()
        assert worker_gid == os.getgid()
        assert not staging_path.exists()
    finally:
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
            check=False, capture_output=True,
        )


@pytest.mark.skipif(
    not os.environ.get("REQUIRE_WORKER_SANDBOX_CI")
    and (not shutil.which("bwrap") or not shutil.which("prlimit")),
    reason="required Goal worker sandbox runtime unavailable",
)
def test_real_goal_runtime_entrypoint_is_invoked_inside_sandbox_and_fails_closed(tmp_path, monkeypatch):
    import json
    import subprocess
    import scripts.run_guarded_runtime as guarded_runtime
    from scripts.autonomous_worker_sandbox import WorkerSandboxError

    repo = Path(__file__).resolve().parents[1]
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        text=True, capture_output=True, check=True,
    ).stdout.strip()
    worktree = tmp_path / "coordinator-worktree"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "--detach", str(worktree), base],
        check=True,
    )
    try:
        assert (worktree / ".git").is_file()
        monkeypatch.setattr(guarded_runtime, "ROOT", worktree)
        monkeypatch.setenv("AUTONOMOUS_TASK_ID", "uhip-confidence-out-of-range-rejection")
        monkeypatch.setenv("LOCAL_MODEL_PROVIDER", "litert-lm")
        monkeypatch.setenv("RSI_MODEL_PROVIDER", "litert-lm")
        monkeypatch.setenv("RSI_LOCAL_TASK_MODEL_NAME", "gemma4-e2b")
        monkeypatch.setenv("RSI_LOCAL_MODEL_NAME", "gemma4-e2b")
        monkeypatch.setenv("RSI_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:9379/v1")
        monkeypatch.setenv("RSI_LOCAL_MODEL_PROTOCOL", "openai-compatible")
        monkeypatch.setenv("LOCAL_MODEL_INFERENCE_VERIFIED", "true")
        monkeypatch.setenv("FREE_ONLY_BILLING_GUARD_CONFIRMED", "true")
        monkeypatch.setenv("AUTONOMOUS_ALLOWED_PATHS", json.dumps(["uhip/tests/test_schema_contracts.py"]))
        monkeypatch.setenv("AUTONOMOUS_WORKER_PATCH_DIR", str(tmp_path))
        monkeypatch.setenv("GITHUB_TOKEN", "coordinator-token-canary")
        monkeypatch.setenv("GH_TOKEN", "duplicate-token-canary")
        monkeypatch.setenv("ORCA_APPROVAL_PRIVATE_KEY_PEM", "private-key-canary")
        monkeypatch.setenv("ORCA_SIGNED_TASK_APPROVAL_JSON", "signed-approval-canary")
        monkeypatch.setenv("ORCA_APPROVAL_PUBLIC_KEYS_JSON", "public-keys-canary")
        monkeypatch.setattr("core.emergency_stop.local_stop_active", lambda root: False)

        with pytest.raises(WorkerSandboxError, match="worker_execution_not_patch_ready"):
            guarded_runtime._run_sandboxed_goal_worker(
                "", expected_base_sha=base, trusted_shared_stop_checker=lambda: False,
            )

        patch_files = list(tmp_path.glob("goal-worker-*.patch"))
        assert len(patch_files) == 1
        metadata = json.loads(
            patch_files[0].with_suffix(".patch.json").read_text(encoding="utf-8")
        )
        # The child must enter the worker-only entrypoint. Code 80 is the
        # coordinator REA path and is never an acceptable sandbox E2E result.
        assert metadata["worker_returncode"] != 80
        assert metadata["worker_returncode"] == 81
        assert metadata["patch_size"] == 0
        assert metadata["base_sha"] == base
    finally:
        subprocess.run(
            ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree)],
            check=False, capture_output=True,
        )


def test_worker_launch_failure_diagnostic_is_bounded_and_redacts_paths():
    import errno
    from scripts.autonomous_worker_sandbox import _worker_launch_failure_reason

    error = PermissionError(errno.EACCES, "Permission denied", "/tmp/private-run/repo")
    reason = _worker_launch_failure_reason(error)
    assert reason == "worker_sandbox_launch_failed:operation=unknown:PermissionError:errno=EACCES:file=repo:file2=unknown"
    assert "/tmp/private-run" not in reason


@pytest.mark.skipif(
    not os.environ.get("REQUIRE_WORKER_SANDBOX_CI")
    and (not shutil.which("bwrap") or not shutil.which("prlimit")),
    reason="required Goal worker sandbox runtime unavailable",
)
def test_real_goal_worker_launch_with_private_model_broker_socket(tmp_path):
    import socket
    import subprocess
    import tempfile
    import threading

    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "worker_marker").write_text("source", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "worker_marker"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test", "-c", "user.email=test@example.invalid",
         "commit", "-qm", "fixture"],
        check=True,
    )

    # Match the production TemporaryDirectory directly under /tmp. The
    # directory is traverse-only (not listable); the socket remains mode 0600.
    with tempfile.TemporaryDirectory(prefix="gemma-model-broker-test-", dir="/tmp") as broker_directory:
        os.chmod(broker_directory, 0o711)
        socket_path = Path(broker_directory) / "gemma-model-broker.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(socket_path))
        socket_path.chmod(0o600)
        # Keep the sandbox mapped to the unprivileged coordinator identity,
        # so a 0600 broker socket is accessible without host-root ownership.
        assert socket_path.stat().st_uid == os.getuid()
        assert socket_path.stat().st_gid == os.getgid()
        host_socket_stat = socket_path.stat()
        host_broker_diag = {
            "host_uid": os.getuid(),
            "host_gid": os.getgid(),
            "socket_uid": host_socket_stat.st_uid,
            "socket_gid": host_socket_stat.st_gid,
            "socket_mode": oct(host_socket_stat.st_mode & 0o777),
            "parent_mode": oct(Path(broker_directory).stat().st_mode & 0o777),
        }
        print(f"PRIVATE_MODEL_BROKER_HOST_DIAG={host_broker_diag}")
        server.listen(1)
        received = []
        peer_credentials = []
        server.settimeout(15)

        def accept_probe():
            connection, _ = server.accept()
            with connection:
                if hasattr(socket, "SO_PEERCRED"):
                    import struct
                    peer_credentials.append(
                        struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    )
                received.append(connection.recv(64))
                connection.sendall(b"ok")
        thread = threading.Thread(target=accept_probe, daemon=True)
        thread.start()
        try:
            code = (
                "import os,socket; "
                "st=os.stat('/run/gemma-model-broker.sock'); "
                "status=open('/proc/self/status').read(); "
                "caps={line.split(':',1)[0]:int(line.split()[1],16) for line in status.splitlines() if line.startswith(('CapEff:','CapPrm:'))}; "
                "no_new_privs=next((line.split()[1] for line in status.splitlines() if line.startswith('NoNewPrivs:')),'0'); "
                "print('BROKER_NAMESPACE_DIAG=' + repr({"
                "'uid':os.getuid(),'gid':os.getgid(),"
                "'socket_uid':st.st_uid,'socket_gid':st.st_gid,"
                "'socket_mode':oct(st.st_mode & 0o777),"
                "'cap_eff':caps.get('CapEff'),'cap_prm':caps.get('CapPrm'),"
                "'no_new_privs':no_new_privs}), flush=True); "
                "assert os.getuid()==st.st_uid and os.getgid()==st.st_gid; "
                "assert no_new_privs=='1' and 0 not in os.getgroups(); "
                "s=socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); "
                "s.settimeout(5); "
                "s.connect('/run/gemma-model-broker.sock'); "
                "s.sendall(b'worker-probe'); "
                "assert s.recv(16)==b'ok'; "
                "s.close(); "
                "print('PRIVATE_MODEL_BROKER_SOCKET=PASS')"
            )
            result = run_sandboxed_worker(
                repo,
                ["-c", code],
                environment={"DEV_INSTRUCTION": "private model broker socket integration probe"},
                stop_checker=lambda: False,
                broker_socket_path=socket_path,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            assert "PRIVATE_MODEL_BROKER_SOCKET=PASS" in result.stdout
            assert received == [b"worker-probe"]
            thread.join(timeout=5)
            if peer_credentials:
                assert len(peer_credentials) == 1
                print(f"PRIVATE_MODEL_BROKER_PEER_CREDENTIALS={peer_credentials[0]}")
            assert not thread.is_alive()
        finally:
            server.close()

@pytest.mark.skipif(
    not os.environ.get("REQUIRE_WORKER_SANDBOX_CI")
    and (not shutil.which("bwrap") or not shutil.which("prlimit")),
    reason="required Goal worker sandbox runtime unavailable",
)
def test_real_goal_worker_sandbox_trusted_stop_can_signal_worker_group(tmp_path):
    """The unprivileged coordinator must be able to stop the complete worker group."""
    import subprocess

    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "worker_marker").write_text("source", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "worker_marker"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test",
         "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"],
        check=True,
    )

    stop_states = iter((False, True))
    result = run_sandboxed_worker(
        repo,
        ["-c", "import time; time.sleep(30)"],
        environment={"DEV_INSTRUCTION": "trusted stop process-group integration probe"},
        timeout=45,
        stop_checker=lambda: next(stop_states),
    )
    assert result.returncode == 82
    assert "worker_terminated_by_trusted_stop_supervisor" in result.stderr


@pytest.mark.skipif(
    not os.environ.get("REQUIRE_WORKER_SANDBOX_CI")
    and (not shutil.which("bwrap") or not shutil.which("prlimit")),
    reason="required Goal worker sandbox runtime unavailable",
)
def test_real_goal_worker_sandbox_stop_does_not_orphan_nested_child(tmp_path):
    import subprocess
    import time

    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "worker_marker").write_text("source", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "worker_marker"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test",
         "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"],
        check=True,
    )
    # This token is visible in the nested child's host /proc cmdline but
    # is not a path mounted into the worker namespace.
    token = f"goal-worker-orphan-probe-{os.getpid()}-{time.time_ns()}"
    child_code = f"import time; print({token!r}, flush=True); time.sleep(30)"
    parent_code = (
        "import subprocess,sys,time; "
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
        "time.sleep(30)"
    )
    stop_states = iter((False, False, True))
    result = run_sandboxed_worker(
        repo,
        ["-c", parent_code],
        environment={"DEV_INSTRUCTION": "nested child trusted stop probe"},
        timeout=45,
        stop_checker=lambda: next(stop_states),
    )
    assert result.returncode == 82
    assert "worker_terminated_by_trusted_stop_supervisor" in result.stderr

    surviving = []
    for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if token.encode() in cmdline.read_bytes():
                surviving.append(str(cmdline))
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
    assert not surviving, f"nested worker child survived trusted STOP: {surviving}"

@pytest.mark.skipif(
    not os.environ.get("REQUIRE_WORKER_SANDBOX_CI")
    and (not shutil.which("bwrap") or not shutil.which("prlimit")),
    reason="required Goal worker sandbox runtime unavailable",
)
def test_real_goal_worker_sandbox_stop_still_exports_patch_and_cleans_up(tmp_path):
    """Exercise the canary's combined STOP + patch export + sandbox cleanup path."""
    import json
    import subprocess

    repo = tmp_path / "source"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    (repo / "allowed.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", ".gitignore", "allowed.py"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=test",
         "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture"],
        check=True,
    )

    patch_path = tmp_path / "worker.patch"
    worker_code = (
        "from pathlib import Path; import py_compile, time; "
        "Path('allowed.py').write_text('value = 2\\n', encoding='utf-8'); "
        "Path('tests/__pycache__').mkdir(parents=True, exist_ok=True); "
        "py_compile.compile('allowed.py', cfile='tests/__pycache__/allowed.pyc'); "
        "time.sleep(30)"
    )
    # Observe the private checkout from the trusted host test process. The
    # pre-launch callback returns false; after the worker's tracked write is
    # visible, STOP is requested and the staging directory must be cleaned up.
    observed_staging = []

    def stop_when_ready():
        for candidate in Path("/tmp").glob("goal-worker-sandbox-*/repo/allowed.py"):
            try:
                cache_file = candidate.parent / "tests/__pycache__/allowed.pyc"
                if (
                    candidate.read_text(encoding="utf-8") == "value = 2\n"
                    and cache_file.is_file()
                ):
                    owner = cache_file.stat()
                    observed_staging.append((candidate.parent.parent, owner.st_uid, owner.st_gid))
                    return True
            except OSError:
                continue
        return False

    result = run_sandboxed_worker(
        repo,
        ["-c", worker_code],
        environment={"DEV_INSTRUCTION": "combined stop and patch export probe"},
        timeout=45,
        stop_checker=stop_when_ready,
        patch_output=patch_path,
    )
    assert result.returncode == 82
    assert "worker_terminated_by_trusted_stop_supervisor" in result.stderr
    assert patch_path.is_file()
    assert b"allowed.py" in patch_path.read_bytes()
    metadata_path = patch_path.with_suffix(".patch.json")
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["schema"] == "goal-worker-patch-v1"
    assert metadata["changed_paths"] == ["allowed.py"]
    assert metadata["worker_returncode"] == 82
    assert patch_path.stat().st_mode & 0o777 == 0o600
    assert metadata_path.stat().st_mode & 0o777 == 0o600
    assert observed_staging
    staging_path, worker_uid, worker_gid = observed_staging[0]
    assert worker_uid == os.getuid()
    assert worker_gid == os.getgid()
    assert not staging_path.exists()

def test_worker_environment_uses_exact_guarded_runtime_entrypoint_marker():
    from scripts.autonomous_worker_sandbox import _worker_environment

    environment = _worker_environment({"AUTONOMOUS_WORKER_SANDBOX": "true"})
    assert environment["AUTONOMOUS_WORKER_SANDBOX"] == "1"

def test_worker_sandbox_probe_verifies_private_netns_and_host_file_ownership(tmp_path, monkeypatch):
    import subprocess
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    namespace = ("test-netns", "/usr/bin/sudo", "/usr/bin/ip", "/usr/bin/nsenter", "/usr/bin/setpriv")
    monkeypatch.setattr(sandbox, "_create_private_network_namespace", lambda: namespace)
    monkeypatch.setattr(sandbox, "_delete_private_network_namespace", lambda value: None)
    monkeypatch.setattr(
        sandbox, "_private_network_namespace_command",
        lambda value, command: [
            value[1], "-n", value[3], f"--net=/var/run/netns/{value[0]}", "--",
            value[4], "--reuid", str(os.getuid()), "--regid", str(os.getgid()),
            "--clear-groups", "--", *command,
        ],
    )
    monkeypatch.setattr(
        sandbox.shutil, "which",
        lambda name: { "bwrap": "/usr/bin/bwrap", "prlimit": "/usr/bin/prlimit", "setpriv": "/usr/bin/setpriv" }.get(name),
    )
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        (repo / f".worker-sandbox-probe-{os.getpid()}").write_text("worker-owned", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "WORKER_SANDBOX_PROBE_OK\\n", "")

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)
    report = sandbox.probe_worker_sandbox(repo)

    assert report["status"] == "PASS"
    assert report["namespace_uid"] == 0
    assert report["namespace_gid"] == 0
    assert report["namespace_root_mapped_to_runner"] is True
    assert report["network_namespace_mutation_blocked"] is True
    assert report["worker_no_new_privs"] is True
    assert report["worker_supplementary_groups_cleared"] is True
    assert report["uid_gid_mapping_restricted_to_runner"] is True
    assert report["host_file_ownership_preserved"] is True
    command = calls[0]
    assert command[:5] == [
        "/usr/bin/sudo", "-n", "/usr/bin/nsenter",
        "--net=/var/run/netns/test-netns", "--",
    ]
    assert command[5:10] == [
        "/usr/bin/setpriv", "--reuid", str(os.getuid()),
        "--regid", str(os.getgid()), "--clear-groups",
    ]
    assert "--unshare-user" in command
    assert "--unshare-net" not in command
    assert command[command.index("--uid") + 1] == "0"
    assert command[command.index("--gid") + 1] == "0"
    bwrap_index = command.index("/usr/bin/bwrap")
    inner = command[command.index("--", bwrap_index) + 1:]
    assert inner[:8] == [
        "/usr/bin/setpriv", "--reuid", str(os.getuid()),
        "--regid", str(os.getgid()), "--clear-groups", "--no-new-privs", "--",
    ]


def test_worker_sandbox_probe_fails_closed_when_private_netns_worker_fails(tmp_path, monkeypatch):
    import subprocess
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    namespace = ("test-netns", "/usr/bin/sudo", "/usr/bin/ip", "/usr/bin/nsenter", "/usr/bin/setpriv")
    monkeypatch.setattr(sandbox, "_create_private_network_namespace", lambda: namespace)
    monkeypatch.setattr(sandbox, "_delete_private_network_namespace", lambda value: None)
    monkeypatch.setattr(
        sandbox, "_private_network_namespace_command",
        lambda value, command: [
            value[1], "-n", value[3], f"--net=/var/run/netns/{value[0]}", "--",
            value[4], "--reuid", str(os.getuid()), "--regid", str(os.getgid()),
            "--clear-groups", "--", *command,
        ],
    )
    monkeypatch.setattr(
        sandbox.shutil, "which",
        lambda name: { "bwrap": "/usr/bin/bwrap", "prlimit": "/usr/bin/prlimit", "setpriv": "/usr/bin/setpriv" }.get(name),
    )
    monkeypatch.setattr(
        sandbox.subprocess, "run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 1, "", "operation not permitted"),
    )
    with pytest.raises(WorkerSandboxError, match="worker_sandbox_probe_failed"):
        sandbox.probe_worker_sandbox(repo)


def test_worker_sandbox_probe_fails_closed_when_launch_is_denied(tmp_path, monkeypatch):
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    namespace = ("test-netns", "/usr/bin/sudo", "/usr/bin/ip", "/usr/bin/nsenter", "/usr/bin/setpriv")
    monkeypatch.setattr(sandbox, "_create_private_network_namespace", lambda: namespace)
    monkeypatch.setattr(sandbox, "_delete_private_network_namespace", lambda value: None)
    monkeypatch.setattr(
        sandbox, "_private_network_namespace_command",
        lambda value, command: [
            value[1], "-n", value[3], f"--net=/var/run/netns/{value[0]}", "--",
            value[4], "--reuid", str(os.getuid()), "--regid", str(os.getgid()),
            "--clear-groups", "--", *command,
        ],
    )
    monkeypatch.setattr(
        sandbox.shutil, "which",
        lambda name: { "bwrap": "/usr/bin/bwrap", "prlimit": "/usr/bin/prlimit", "setpriv": "/usr/bin/setpriv" }.get(name),
    )

    def denied(*args, **kwargs):
        raise PermissionError("private runner detail")

    monkeypatch.setattr(sandbox.subprocess, "run", denied)
    with pytest.raises(WorkerSandboxError, match="worker_sandbox_probe_launch_failed"):
        sandbox.probe_worker_sandbox(repo)


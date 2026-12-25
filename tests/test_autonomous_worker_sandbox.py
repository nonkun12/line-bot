from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from scripts.autonomous_worker_sandbox import (
    WorkerSandboxError,
    build_worker_sandbox_command,
    run_sandboxed_worker,
)


@pytest.mark.skipif(
    not shutil.which("sudo") or not shutil.which("bwrap") or not shutil.which("prlimit"),
    reason="sudo/bubblewrap/prlimit unavailable outside the required worker sandbox CI job",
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
    monkeypatch.setenv("WORKER_HOST_SECRET", "host-secret-must-not-cross")
    code = f"""\
import os
import socket
from pathlib import Path

assert not Path("/proc/{coordinator_pid}").exists(), "host pid visible"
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


def test_worker_sandbox_rejects_credentials_and_unapproved_environment_keys(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    with pytest.raises(WorkerSandboxError, match="worker_environment_key_not_allowlisted"):
        build_worker_sandbox_command(repo, ["-c", "pass"], environment={"GITHUB_TOKEN": "secret"})


def test_worker_sandbox_fails_closed_when_required_runtime_is_missing(tmp_path, monkeypatch):
    from scripts import autonomous_worker_sandbox as sandbox

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    with pytest.raises(WorkerSandboxError, match="worker_sandbox_runtime_unavailable"):
        build_worker_sandbox_command(repo, ["-c", "pass"])

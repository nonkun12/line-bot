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
    (repo / "allowed.py").write_text("value = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "allowed.py"], check=True)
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
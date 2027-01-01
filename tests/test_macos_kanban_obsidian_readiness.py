import json
import os
import stat
import sqlite3
from pathlib import Path

from scripts import macos_kanban_obsidian_readiness as readiness


def test_missing_kanban_database_is_warning_and_is_not_created(tmp_path: Path):
    db_path = tmp_path / "kanban.db"

    status, detail = readiness.check_kanban_database(db_path)

    assert status == "WARN"
    assert "not present" in detail
    assert not db_path.exists()


def test_kanban_database_health_check_is_read_only(tmp_path: Path):
    db_path = tmp_path / "kanban.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO tasks(id, status) VALUES (?, ?)",
            [("task-1", "ready"), ("task-2", "blocked"), ("task-3", "ready")],
        )

    before = db_path.stat().st_size
    status, detail = readiness.check_kanban_database(db_path)

    assert status == "PASS"
    assert "quick_check=ok" in detail
    assert "tasks=3" in detail
    assert "blocked:1" in detail
    assert "ready:2" in detail
    assert db_path.stat().st_size == before


def test_kanban_database_with_missing_tasks_table_fails_closed(tmp_path: Path):
    db_path = tmp_path / "kanban.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER)")

    status, detail = readiness.check_kanban_database(db_path)

    assert status == "FAIL"
    assert "tasks table is missing" in detail


def test_readiness_report_never_exposes_bridge_key(monkeypatch, tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setenv("OBSIDIAN_BRIDGE_SERVER_URL", "https://example.invalid")
    monkeypatch.setenv("OBSIDIAN_BRIDGE_KEY", "secret-canary-never-logged")
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    monkeypatch.delenv("HERMES_KANBAN_HOME", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)

    report = readiness.collect_checks(home=tmp_path)
    rendered = repr(report)

    assert "secret-canary-never-logged" not in rendered
    assert report["external_requests"] == 0
    assert report["project_writes"] == 0


def test_load_env_file_ignores_comments_and_strips_quotes(tmp_path: Path):
    env_path = tmp_path / "bridge.env"
    env_path.write_text(
        '# ignored\nexport OBSIDIAN_BRIDGE_KEY="not-for-logs"\n'
        "OBSIDIAN_VAULT_PATH='/tmp/my vault'\n",
        encoding="utf-8",
    )

    loaded = readiness.load_env_file(env_path)

    assert loaded == {
        "OBSIDIAN_BRIDGE_KEY": "not-for-logs",
        "OBSIDIAN_VAULT_PATH": "/tmp/my vault",
    }



def test_write_report_appends_jsonl_replaces_latest_and_restricts_permissions(
    monkeypatch, tmp_path: Path
):
    log_dir = tmp_path / "private" / "audit"
    log_file = log_dir / "readiness.jsonl"
    latest_file = log_dir / "readiness-latest.json"
    monkeypatch.setattr(readiness, "LOG_DIR", log_dir)
    monkeypatch.setattr(readiness, "LOG_FILE", log_file)
    monkeypatch.setattr(readiness, "LATEST_FILE", latest_file)

    first_report = {"overall": "WARN", "checks": [{"name": "first", "status": "WARN"}]}
    latest_report = {"overall": "PASS", "checks": [{"name": "second", "status": "PASS"}]}
    readiness.write_report(first_report)
    readiness.write_report(latest_report)

    lines = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert lines == [first_report, latest_report]
    assert json.loads(latest_file.read_text(encoding="utf-8")) == latest_report
    assert not latest_file.with_suffix(".json.tmp").exists()

    if os.name == "posix":
        assert stat.S_IMODE(log_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(latest_file.stat().st_mode) == 0o600



def test_check_repo_fails_for_directory_without_readable_git_metadata(monkeypatch, tmp_path: Path):
    from types import SimpleNamespace

    repo = tmp_path / "not-a-repository"
    repo.mkdir()
    commands = []

    def fake_run(command):
        commands.append(command)
        return SimpleNamespace(returncode=128, stdout="", stderr="fatal: not a git repository")

    monkeypatch.setattr(readiness, "_run", fake_run)

    result = readiness.check_repo("candidate", repo)

    assert result == {
        "name": "candidate",
        "status": "FAIL",
        "detail": "directory is not a readable Git repository",
    }
    assert len(commands) == 1
    assert commands[0][-2:] == ["rev-parse", "--show-toplevel"]



def test_main_returns_one_when_readiness_report_is_fail(monkeypatch):
    report = {"overall": "FAIL", "checks": []}
    monkeypatch.setattr(readiness, "collect_checks", lambda: report)
    monkeypatch.setattr(readiness, "write_report", lambda _report: None)

    assert readiness.main() == 1

# Covers the successful WARN readiness outcome.
def test_main_returns_zero_when_readiness_report_is_not_fail(monkeypatch):
    report = {"overall": "WARN", "checks": []}
    monkeypatch.setattr(readiness, "collect_checks", lambda: report)
    monkeypatch.setattr(readiness, "write_report", lambda _report: None)

    assert readiness.main() == 0

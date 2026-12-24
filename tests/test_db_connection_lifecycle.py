from __future__ import annotations

import sqlite3

import pytest

import db


def test_get_conn_context_commits_and_closes_connection(tmp_path, monkeypatch):
    database = tmp_path / "connection-lifecycle.sqlite3"
    monkeypatch.setattr(db, "DB", str(database))

    connection = db.get_conn()
    with connection as managed:
        assert managed is connection
        managed.execute("CREATE TABLE lifecycle (value TEXT NOT NULL)")
        managed.execute("INSERT INTO lifecycle(value) VALUES ('committed')")

    # sqlite3.Connection.__exit__ commits/rolls back but does not close.
    # get_conn's context-managed handles must be fully released on Python 3.13+.
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")

    with sqlite3.connect(database) as verifier:
        assert verifier.execute("SELECT value FROM lifecycle").fetchone() == ("committed",)


def test_get_conn_context_rolls_back_and_closes_connection(tmp_path, monkeypatch):
    database = tmp_path / "connection-rollback.sqlite3"
    monkeypatch.setattr(db, "DB", str(database))

    with sqlite3.connect(database) as setup:
        setup.execute("CREATE TABLE lifecycle (value TEXT NOT NULL)")

    connection = db.get_conn()
    with pytest.raises(RuntimeError, match="rollback"):
        with connection as managed:
            managed.execute("INSERT INTO lifecycle(value) VALUES ('uncommitted')")
            raise RuntimeError("rollback")

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connection.execute("SELECT 1")

    with sqlite3.connect(database) as verifier:
        assert verifier.execute("SELECT COUNT(*) FROM lifecycle").fetchone() == (0,)

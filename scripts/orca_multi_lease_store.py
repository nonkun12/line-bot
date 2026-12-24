"""SQLite compare-and-swap persistence for the multi-lease queue."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Callable

from scripts.orca_multi_lease_queue import MultiLeaseError, validate_state


class SQLiteMultiLeaseStore:
    """Durable atomic state store; one successful transition per revision."""

    def __init__(self, database_path: str, initial_state: dict):
        if not isinstance(database_path, str) or not database_path:
            raise ValueError("database_path_required")
        self.database_path = database_path
        validate_state(initial_state)
        if database_path != ":memory:":
            Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            if database_path != ":memory:":
                connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS multi_lease_state "
                "(singleton INTEGER PRIMARY KEY CHECK(singleton = 1), "
                "revision INTEGER NOT NULL, payload TEXT NOT NULL)"
            )
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT revision FROM multi_lease_state WHERE singleton = 1"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO multi_lease_state(singleton, revision, payload) VALUES(1, ?, ?)",
                    (initial_state["revision"], json.dumps(initial_state, sort_keys=True)),
                )
            connection.commit()

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=15, isolation_level=None)
        connection.execute("PRAGMA busy_timeout = 15000")
        if self.database_path != ":memory:":
            connection.execute("PRAGMA synchronous = FULL")
        return connection

    def snapshot(self) -> dict:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT payload FROM multi_lease_state WHERE singleton = 1"
            ).fetchone()
        if row is None:
            raise MultiLeaseError("store_state_missing")
        state = json.loads(row[0])
        validate_state(state)
        return state

    def transact(self, *, expected_revision: int, transition: Callable[[dict], dict]) -> dict:
        if type(expected_revision) is not int or not callable(transition):
            raise MultiLeaseError("store_transaction_input_invalid")
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT revision, payload FROM multi_lease_state WHERE singleton = 1"
            ).fetchone()
            if row is None:
                connection.rollback()
                raise MultiLeaseError("store_state_missing")
            current_revision, payload = row
            if current_revision != expected_revision:
                connection.rollback()
                raise MultiLeaseError("revision_conflict")
            current = json.loads(payload)
            validate_state(current)
            candidate = transition(current)
            validate_state(candidate)
            if candidate["revision"] != expected_revision + 1:
                connection.rollback()
                raise MultiLeaseError("transition_must_increment_revision_once")
            encoded = json.dumps(candidate, sort_keys=True)
            cursor = connection.execute(
                "UPDATE multi_lease_state SET revision = ?, payload = ? "
                "WHERE singleton = 1 AND revision = ?",
                (candidate["revision"], encoded, expected_revision),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                raise MultiLeaseError("revision_conflict")
            connection.commit()
        return candidate

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from scripts.distributed_loop_scheduler_circuit_breaker import (
    consecutive_scheduler_failures,
    main,
)


def run(run_id: int, conclusion: str, created_at: str) -> dict:
    return {
        "id": run_id,
        "status": "completed",
        "conclusion": conclusion,
        "created_at": created_at,
    }


def test_opens_after_two_newest_consecutive_failures():
    rows = [
        run(12, "failure", "2026-12-06T08:30:00Z"),
        run(11, "failure", "2026-12-06T08:00:00Z"),
        run(10, "success", "2026-12-06T07:30:00Z"),
    ]
    assert consecutive_scheduler_failures(rows, current_run_id="13") == 2


def test_success_resets_consecutive_failure_count():
    rows = [
        run(12, "failure", "2026-12-06T08:30:00Z"),
        run(11, "success", "2026-12-06T08:00:00Z"),
        run(10, "failure", "2026-12-06T07:30:00Z"),
    ]
    assert consecutive_scheduler_failures(rows, current_run_id="13") == 1


def test_ignores_current_and_incomplete_runs():
    rows = [
        run(13, "failure", "2026-12-06T09:00:00Z"),
        {"id": 12, "status": "in_progress", "conclusion": None, "created_at": "2026-12-06T08:30:00Z"},
        run(11, "failure", "2026-12-06T08:00:00Z"),
    ]
    assert consecutive_scheduler_failures(rows, current_run_id="13") == 1


@pytest.mark.parametrize("rows", [None, {}, [{"id": 1}], [{"id": 1, "status": "completed", "conclusion": "mystery", "created_at": "bad"}]])
def test_rejects_invalid_run_evidence(rows):
    with pytest.raises(ValueError):
        consecutive_scheduler_failures(rows, current_run_id="13")


def test_rejects_timezone_naive_timestamps():
    rows = [run(12, "failure", "2026-12-06T08:30:00")]
    with pytest.raises(ValueError, match="timezone"):
        consecutive_scheduler_failures(rows, current_run_id="13")


def test_cli_fails_closed_for_missing_or_invalid_evidence(tmp_path: Path, monkeypatch, capsys):
    evidence = tmp_path / "runs.json"
    evidence.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["circuit-breaker", "--runs-file", str(evidence), "--current-run-id", "13"])
    assert main() == 2
    assert "SCHEDULER_CIRCUIT_BREAKER=UNKNOWN" in capsys.readouterr().out


def test_cli_opens_on_two_failures(tmp_path: Path, monkeypatch, capsys):
    evidence = tmp_path / "runs.json"
    evidence.write_text(json.dumps({"workflow_runs": [
        run(12, "failure", "2026-12-06T08:30:00Z"),
        run(11, "failure", "2026-12-06T08:00:00Z"),
    ]}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["circuit-breaker", "--runs-file", str(evidence), "--current-run-id", "13"])
    assert main() == 1
    assert "SCHEDULER_CIRCUIT_BREAKER=OPEN" in capsys.readouterr().out

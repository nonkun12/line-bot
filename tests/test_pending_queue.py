import sqlite3

from core.pending_queue import PendingQueue


def test_unapproved_task_is_not_claimed(tmp_path):
    queue = PendingQueue(tmp_path / "queue.db")
    task_id = queue.enqueue("save this to Obsidian")
    assert queue.claim_next() is None
    assert queue.get(task_id).status == "PENDING"


def test_approved_task_is_claimed_and_can_finish(tmp_path):
    queue = PendingQueue(tmp_path / "queue.db")
    task_id = queue.enqueue("run Hermes task")
    assert queue.approve(task_id)
    task = queue.claim_next()
    assert task is not None
    assert task.task_id == task_id
    assert task.status == "RUNNING"

    assert queue.finish(task_id, status="PASS", result="verified", sha="abc123", claim_token=task.claim_token)
    finished = queue.get(task_id)
    assert finished.status == "PASS"
    assert finished.sha == "abc123"


def test_interrupted_running_task_returns_to_pending_not_success(tmp_path):
    queue = PendingQueue(tmp_path / "queue.db")
    task_id = queue.enqueue("continue later")
    assert queue.approve(task_id)
    claimed = queue.claim_next()
    assert claimed is not None
    assert claimed.claim_token
    assert queue.recover_running(task_id)

    recovered = queue.get(task_id)
    assert recovered.status == "PENDING"
    assert recovered.retry_count == 1
    assert recovered.result is None


def test_terminal_state_cannot_be_finished_twice(tmp_path):
    queue = PendingQueue(tmp_path / "queue.db")
    task_id = queue.enqueue("one shot")
    assert queue.approve(task_id)
    claimed = queue.claim_next()
    assert claimed is not None
    assert queue.finish(task_id, status="FAILED", error="test", claim_token=claimed.claim_token)
    assert not queue.finish(task_id, status="PASS", result="late", claim_token=claimed.claim_token)



def test_stale_worker_cannot_finish_after_task_is_reclaimed(tmp_path):
    queue = PendingQueue(tmp_path / "queue.db")
    task_id = queue.enqueue("fenced worker")
    assert queue.approve(task_id)

    first_claim = queue.claim_next()
    assert first_claim is not None
    assert first_claim.claim_token

    assert queue.recover_running(task_id)
    second_claim = queue.claim_next()
    assert second_claim is not None
    assert second_claim.claim_token
    assert second_claim.claim_token != first_claim.claim_token

    assert not queue.finish(
        task_id, status="PASS", result="stale result",
        claim_token=first_claim.claim_token,
    )
    assert queue.get(task_id).status == "RUNNING"
    assert queue.finish(
        task_id, status="PASS", result="current result",
        claim_token=second_claim.claim_token,
    )
    assert queue.get(task_id).result == "current result"


def test_finish_requires_claim_token(tmp_path):
    queue = PendingQueue(tmp_path / "queue.db")
    task_id = queue.enqueue("token required")
    assert queue.approve(task_id)
    assert queue.claim_next() is not None

    import pytest
    with pytest.raises(TypeError):
        queue.finish(task_id, status="PASS")



def test_existing_database_schema_is_migrated_with_claim_token(tmp_path):
    db_path = tmp_path / "legacy-queue.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE queue_tasks (
                task_id TEXT PRIMARY KEY,
                request TEXT NOT NULL,
                source TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL CHECK (
                    status IN ('PENDING', 'RUNNING', 'PASS', 'FAILED', 'BLOCKED')
                ),
                retry_count INTEGER NOT NULL DEFAULT 0,
                approval_required INTEGER NOT NULL DEFAULT 1,
                approved INTEGER NOT NULL DEFAULT 0,
                result TEXT,
                sha TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO queue_tasks
            (task_id, request, source, priority, status, retry_count,
             approval_required, approved, created_at, updated_at)
            VALUES ('legacy-task', 'legacy request', 'line', 0, 'PENDING',
                    0, 1, 1, '2026-01-01T00:00:00+00:00',
                    '2026-01-01T00:00:00+00:00')
            """
        )

    queue = PendingQueue(db_path)
    claimed = queue.claim_next()
    assert claimed is not None
    assert claimed.task_id == "legacy-task"
    assert claimed.claim_token
    assert queue.finish(
        claimed.task_id,
        status="PASS",
        result="migrated",
        claim_token=claimed.claim_token,
    )

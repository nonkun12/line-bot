import tempfile
import threading
import unittest
from pathlib import Path
from datetime import datetime, timezone

from scripts.orca_multi_lease_queue import new_state, claim_batch, MultiLeaseError
from scripts.orca_multi_lease_store import SQLiteMultiLeaseStore

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
BASE = "a" * 40


def queued_task():
    return {"task_id": "task-1", "base_sha": BASE, "status": "queued",
            "attempts": 0, "max_attempts": 2, "active_lease_id": None,
            "approval": {"task_id": "task-1", "base_sha": BASE, "approval_id": "approval-1"}}


class SQLiteMultiLeaseStoreTests(unittest.TestCase):
    def test_persists_successful_revision_transition(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMultiLeaseStore(str(Path(tmp) / "queue.sqlite3"),
                                          new_state(tasks=[queued_task()]))
            result = store.transact(
                expected_revision=0,
                transition=lambda state: claim_batch(
                    state, expected_revision=0,
                    workers=[{"owner": "worker", "run_id": "run", "source_run_id": "515000", "source_run_attempt": 1}],
                    approval_verifier=lambda *_: True,
                    task_validator=lambda *_: True, now=NOW,
                )[0],
            )
            self.assertEqual(result["revision"], 1)
            self.assertEqual(store.snapshot()["leases"].keys(), result["leases"].keys())

    def test_concurrent_writers_cannot_both_commit_same_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMultiLeaseStore(str(Path(tmp) / "queue.sqlite3"),
                                          new_state(tasks=[queued_task()]))
            barrier = threading.Barrier(2)
            outcomes = []
            lock = threading.Lock()

            def writer(owner):
                barrier.wait(timeout=5)
                def transition(state):
                    return claim_batch(
                        state, expected_revision=0,
                        workers=[{"owner": owner, "run_id": f"run-{owner}", "source_run_id": "515000", "source_run_attempt": 1}],
                        approval_verifier=lambda *_: True,
                        task_validator=lambda *_: True, now=NOW,
                    )[0]
                try:
                    store.transact(expected_revision=0, transition=transition)
                    value = "committed"
                except MultiLeaseError as exc:
                    value = str(exc)
                with lock:
                    outcomes.append(value)

            threads = [threading.Thread(target=writer, args=(f"w{i}",)) for i in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(outcomes.count("committed"), 1)
            self.assertEqual(outcomes.count("revision_conflict"), 1)
            final = store.snapshot()
            self.assertEqual(final["revision"], 1)
            self.assertEqual(len(final["leases"]), 1)

    def test_rejects_transition_that_does_not_advance_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMultiLeaseStore(str(Path(tmp) / "queue.sqlite3"), new_state())
            with self.assertRaisesRegex(MultiLeaseError, "increment_revision_once"):
                store.transact(expected_revision=0, transition=lambda state: state)
            self.assertEqual(store.snapshot()["revision"], 0)


if __name__ == "__main__":
    unittest.main()

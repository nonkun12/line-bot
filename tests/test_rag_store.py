import pytest

from rag_store import RagStore


def test_add_and_search_japanese_text(tmp_path):
    store = RagStore(tmp_path / "rag.sqlite3")
    stored = store.add_document(
        namespace="engineering",
        source="test",
        source_id="recovery-1",
        title="Recovery AI",
        content="分散Loopのキューが空になったら次のタスクを補充する。",
        metadata={"status": "verified"},
    )

    results = store.search(namespace="engineering", query="キューが空", limit=3)

    assert stored["source_id"] == "recovery-1"
    assert len(results) == 1
    assert results[0]["title"] == "Recovery AI"
    assert results[0]["metadata"] == {"status": "verified"}
    assert "キューが空" in results[0]["snippet"]


def test_upsert_is_idempotent_for_same_source(tmp_path):
    store = RagStore(tmp_path / "rag.sqlite3")
    first = store.add_document(
        namespace="engineering", source="github", source_id="issue-12",
        title="Queue refill", content="Create a bounded task when queue is empty.",
    )
    second = store.add_document(
        namespace="engineering", source="github", source_id="issue-12",
        title="Queue refill", content="Create a bounded task when queue is empty.",
    )
    assert first["id"] == second["id"]
    assert store.search(namespace="engineering", query="queue", limit=5).__len__() == 1


def test_namespace_isolation(tmp_path):
    store = RagStore(tmp_path / "rag.sqlite3")
    store.add_document(
        namespace="user-a", source="note", source_id="1",
        title="Private", content="unique blue lantern",
    )
    store.add_document(
        namespace="user-b", source="note", source_id="1",
        title="Other", content="unique blue lantern",
    )

    results = store.search(namespace="user-a", query="unique blue lantern")
    assert len(results) == 1
    assert results[0]["title"] == "Private"


@pytest.mark.parametrize("limit", [0, -1, 21, True])
def test_rejects_invalid_limit(tmp_path, limit):
    store = RagStore(tmp_path / "rag.sqlite3")
    with pytest.raises(ValueError):
        store.search(namespace="engineering", query="test", limit=limit)


def test_rejects_empty_document(tmp_path):
    store = RagStore(tmp_path / "rag.sqlite3")
    with pytest.raises(ValueError):
        store.add_document(
            namespace="engineering", source="test", source_id="empty", content="  "
        )


def test_rejects_sensitive_metadata_key(tmp_path):
    store = RagStore(tmp_path / "rag.sqlite3")
    with pytest.raises(ValueError, match="sensitive"):
        store.add_document(
            namespace="engineering",
            source="test",
            source_id="secret",
            content="not a credential",
            metadata={"api_key": "should-not-be-stored"},
        )



def test_sqlite_connections_are_closed_after_write_and_search(tmp_path, monkeypatch):
    store = RagStore(tmp_path / "rag.sqlite3")
    original_connect = __import__("sqlite3").connect
    opened = []

    def tracked_connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(store, "_connect", tracked_connect)
    store.add_document(
        namespace="engineering", source="test", source_id="close-check",
        content="connection lifecycle",
    )
    with pytest.raises(__import__("sqlite3").ProgrammingError, match="closed"):
        opened[-1].execute("SELECT 1")

    store.search(namespace="engineering", query="connection lifecycle")
    with pytest.raises(__import__("sqlite3").ProgrammingError, match="closed"):
        opened[-1].execute("SELECT 1")

from __future__ import annotations

import json
import threading

import pytest

from scripts import three_worker_lfm3_canary as canary


def test_ollama_endpoint_is_loopback_only(monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    assert canary._ollama_url() == "http://127.0.0.1:11434/api/chat"
    monkeypatch.setenv("OLLAMA_HOST", "https://example.com")
    with pytest.raises(ValueError, match="loopback"):
        canary._ollama_url()
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434/?target=example.com")
    with pytest.raises(ValueError, match="endpoint"):
        canary._ollama_url()


def test_redirects_are_rejected() -> None:
    handler = canary._NoRedirect()
    request = canary.urllib.request.Request("http://127.0.0.1:11434/api/chat")
    assert handler.redirect_request(
        request, None, 302, "Found", {}, "http://127.0.0.2:11434/steal"
    ) is None


def test_serial_progress_does_not_count_as_three_way_interleaving() -> None:
    # Long serialized requests exceed the shared progress window.
    events = [
        (timestamp, worker)
        for worker, start in (("worker-a", 0.0), ("worker-b", 2.0), ("worker-c", 4.0))
        for timestamp in (start, start + 0.2, start + 0.4)
    ]
    assert canary._max_interleaved_progress_cycles(
        events, canary.PROGRESS_WINDOW_SECONDS
    ) < canary.MIN_CHUNKS_PER_WORKER_IN_WINDOW


def test_short_but_fully_serial_generations_do_not_pass() -> None:
    # All three generations fit in 1.5s, but each worker emits one contiguous run.
    events = [
        (timestamp, worker)
        for worker, start in (("worker-a", 0.00), ("worker-b", 0.15), ("worker-c", 0.30))
        for timestamp in (start, start + 0.03, start + 0.06, start + 0.09)
    ]
    assert canary._max_interleaved_progress_cycles(
        events, canary.PROGRESS_WINDOW_SECONDS
    ) == 1


def test_three_workers_make_interleaved_progress_and_never_authorize(monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    chunk_barrier = threading.Barrier(len(canary.WORKERS))

    class FakeResponse:
        def __init__(self, chunks: list[dict]) -> None:
            self.lines = iter([(json.dumps(c) + "\n").encode() for c in chunks])
            self.fp = type("FP", (), {"raw": type("Raw", (), {"_sock": type("Sock", (), {"settimeout": lambda *_: None})()})()})()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def readline(self, _limit: int) -> bytes:
            line = next(self.lines, b"")
            if line:
                chunk_barrier.wait(timeout=3)
            return line

    class FakeOpener:
        def open(self, request, timeout):
            assert timeout == canary.REQUEST_TIMEOUT_SECONDS
            payload = json.loads(request.data.decode())
            assert payload["think"] is False
            assert payload["options"]["num_predict"] >= 64
            marker = payload["messages"][-1]["content"].split("marker ", 1)[1].split()[0]
            return FakeResponse([
                {"message": {"content": marker}, "done": False},
                {"message": {"content": " ORBIT"}, "done": False},
                {"message": {"content": " ORBIT"}, "done": False},
                {"message": {"content": " ORBIT"}, "done": False},
                {"message": {"content": ""}, "done": True, "eval_count": 4},
            ])

    def fake_build_opener(*handlers):
        assert any(isinstance(h, canary.urllib.request.ProxyHandler) and h.proxies == {} for h in handlers)
        assert any(isinstance(h, canary._NoRedirect) for h in handlers)
        return FakeOpener()

    monkeypatch.setattr(canary.urllib.request, "build_opener", fake_build_opener)
    result = canary.run_canary()

    assert result["status"] == "PASS"
    assert result["evidence_level"] == "L2_interleaved_http_stream_progress"
    assert result["max_interleaved_progress_cycles"] >= canary.MIN_CHUNKS_PER_WORKER_IN_WINDOW
    assert result["internal_model_parallelism_proven"] is False
    assert {row["worker_id"] for row in result["workers"]} == set(canary.WORKERS)
    assert all(row["marker_verified"] for row in result["workers"])
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False

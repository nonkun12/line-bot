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


def test_three_workers_measure_overlapping_streamed_generations_and_never_authorize(
    monkeypatch,
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")

    stream_barrier = threading.Barrier(len(canary.WORKERS))

    class FakeResponse:
        def __init__(self, lines: list[bytes]) -> None:
            self.lines = iter(lines)
            self.read_count = 0

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def readline(self, _limit: int) -> bytes:
            self.read_count += 1
            # All workers must reach the active-stream point together. This
            # fails if the executor is accidentally reduced to one worker.
            if self.read_count == 2:
                stream_barrier.wait(timeout=3)
            return next(self.lines, b"")

    def fake_urlopen(request, timeout):
        assert timeout == canary.REQUEST_TIMEOUT_SECONDS
        payload = json.loads(request.data.decode("utf-8"))
        assert payload["stream"] is True
        prompt = payload["messages"][-1]["content"]
        marker = prompt.rsplit(" ", 1)[-1]
        chunks = [
            {"message": {"content": marker}, "done": False},
            {
                "message": {"content": ""},
                "done": True,
                "total_duration": 100_000_000,
                "eval_count": 4,
            },
        ]
        return FakeResponse([
            (json.dumps(chunk) + "\n").encode("utf-8") for chunk in chunks
        ])

    monkeypatch.setattr(canary.urllib.request, "urlopen", fake_urlopen)
    result = canary.run_canary()

    assert result["status"] == "PASS"
    assert result["worker_count"] == 3
    assert result["passed_workers"] == 3
    assert result["max_concurrent_streams"] == 3
    assert {row["worker_id"] for row in result["workers"]} == set(canary.WORKERS)
    assert all(row["marker_verified"] for row in result["workers"])
    assert all(row["ollama_metrics"]["eval_count"] == 4 for row in result["workers"])
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False

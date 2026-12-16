from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from scripts import three_worker_lfm3_canary as canary


def test_ollama_endpoint_is_loopback_only(monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")
    assert canary._ollama_url() == "http://127.0.0.1:11434/api/chat"
    monkeypatch.setenv("OLLAMA_HOST", "https://example.com")
    with pytest.raises(ValueError, match="loopback"):
        canary._ollama_url()


def test_three_workers_make_overlapping_real_request_calls_and_never_authorize(
    monkeypatch,
) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:11434")

    class FakeResponse:
        def __init__(self, body: bytes) -> None:
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, _limit: int) -> bytes:
            return self.body

    def fake_urlopen(request, timeout):
        assert timeout == canary.REQUEST_TIMEOUT_SECONDS
        payload = json.loads(request.data.decode("utf-8"))
        prompt = payload["messages"][-1]["content"]
        marker = prompt.rsplit(" ", 1)[-1]
        time.sleep(0.05)
        return FakeResponse(json.dumps({
            "message": {"content": marker},
        }).encode("utf-8"))

    monkeypatch.setattr(canary.urllib.request, "urlopen", fake_urlopen)
    result = canary.run_canary()

    assert result["status"] == "PASS"
    assert result["worker_count"] == 3
    assert result["passed_workers"] == 3
    assert result["max_in_flight_requests"] == 3
    assert {row["worker_id"] for row in result["workers"]} == set(canary.WORKERS)
    assert all(row["marker_verified"] for row in result["workers"])
    assert result["execution_authorized"] is False
    assert result["patch_authorized"] is False
    assert result["merge_deploy_authorized"] is False

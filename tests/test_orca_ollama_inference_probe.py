from __future__ import annotations

import hashlib

import pytest

from scripts import orca_ollama_inference_probe as probe


def test_run_probe_requires_real_model_and_completed_response(monkeypatch):
    calls = []

    def fake_request(url, payload=None):
        calls.append((url, payload))
        if url.endswith("/api/tags"):
            return {"models": [{
                "name": probe.MODEL,
                "digest": "a" * 64,
            }]}
        return {
            "model": probe.MODEL,
            "done": True,
            "message": {"content": "ORCA_LOCAL_INFERENCE_OK"},
        }

    monkeypatch.setattr(probe, "_json_request", fake_request)
    result = probe.run_probe(
        repository="nonkun12/line-bot",
        run_id="12345",
        run_attempt="1",
        base_sha="b" * 40,
    )
    assert result["schema"] == probe.SCHEMA
    assert result["local_inference_verified"] is True
    assert result["model_digest"] == "a" * 64
    assert result["response_sha256"] == hashlib.sha256(
        b"ORCA_LOCAL_INFERENCE_OK"
    ).hexdigest()
    assert len(calls) == 2
    assert calls[1][1]["model"] == probe.MODEL
    assert calls[1][1]["think"] is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"repository": "bad", "run_id": "1", "run_attempt": "1", "base_sha": "b" * 40},
        {"repository": "nonkun12/line-bot", "run_id": "0", "run_attempt": "1", "base_sha": "b" * 40},
        {"repository": "nonkun12/line-bot", "run_id": "1", "run_attempt": "1", "base_sha": "z" * 40},
    ],
)
def test_run_probe_rejects_invalid_run_identity(kwargs):
    with pytest.raises(probe.ProbeError):
        probe.run_probe(**kwargs)


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1:11434",
        "http://example.com:11434",
        "http://127.0.0.1:11435",
        "http://127.0.0.1:11434/path",
        "http://user@127.0.0.1:11434",
    ],
)
def test_run_probe_rejects_non_loopback_or_ambiguous_endpoint(monkeypatch, endpoint):
    monkeypatch.setattr(
        probe,
        "_json_request",
        lambda *_args, **_kwargs: pytest.fail("network must not be called"),
    )
    with pytest.raises(probe.ProbeError, match="model_endpoint"):
        probe.run_probe(
            repository="nonkun12/line-bot",
            run_id="1",
            run_attempt="1",
            base_sha="b" * 40,
            endpoint=endpoint,
        )


def test_run_probe_rejects_missing_model(monkeypatch):
    monkeypatch.setattr(probe, "_json_request", lambda *_args, **_kwargs: {"models": []})
    with pytest.raises(probe.ProbeError, match="approved_model_missing"):
        probe.run_probe(
            repository="nonkun12/line-bot",
            run_id="1",
            run_attempt="1",
            base_sha="b" * 40,
        )


def test_run_probe_rejects_incomplete_inference(monkeypatch):
    def fake_request(url, payload=None):
        if url.endswith("/api/tags"):
            return {"models": [{
                "name": probe.MODEL,
                "digest": "a" * 64,
            }]}
        return {"model": probe.MODEL, "done": False, "message": {"content": "partial"}}

    monkeypatch.setattr(probe, "_json_request", fake_request)
    with pytest.raises(probe.ProbeError, match="inference_not_completed"):
        probe.run_probe(
            repository="nonkun12/line-bot",
            run_id="1",
            run_attempt="1",
            base_sha="b" * 40,
        )

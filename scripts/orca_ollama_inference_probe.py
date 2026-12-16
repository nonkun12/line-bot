"""Prove that the approved Ollama model actually answers on this runner.

The probe is read-only: it sends one fixed, non-sensitive prompt and records
only identity, model digest, and a hash of the response. It never executes
repository tasks or writes to the repository.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

SCHEMA = "orca-ollama-inference-proof-v1"
MODEL = "lfm3:1.7b-qad-q4_0"
ENDPOINT = "http://127.0.0.1:11434"


class ProbeError(RuntimeError):
    """The local model inference cannot be proven."""


def _json_request(url: str, payload: dict | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            value = json.loads(response.read(2_000_000).decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, ValueError):
        raise ProbeError("ollama_api_unavailable_or_invalid") from None
    if not isinstance(value, dict):
        raise ProbeError("ollama_api_response_invalid")
    return value


def run_probe(*, repository: str, run_id: str, run_attempt: str,
              base_sha: str, endpoint: str = ENDPOINT) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository or ""):
        raise ProbeError("repository_identity_invalid")
    if not (run_id.isdigit() and int(run_id) > 0
            and run_attempt.isdigit() and int(run_attempt) > 0):
        raise ProbeError("workflow_run_identity_invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", base_sha or ""):
        raise ProbeError("workflow_commit_identity_invalid")
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError:
        raise ProbeError("model_endpoint_invalid") from None
    if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}
            or port != 11434 or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
        raise ProbeError("model_endpoint_not_loopback")

    tags = _json_request(endpoint.rstrip("/") + "/api/tags")
    models = tags.get("models")
    if not isinstance(models, list):
        raise ProbeError("ollama_model_inventory_invalid")
    matches = [item for item in models if isinstance(item, dict)
               and item.get("name") == MODEL]
    if len(matches) != 1:
        raise ProbeError("approved_model_missing_or_ambiguous")
    digest = matches[0].get("digest")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ProbeError("approved_model_digest_invalid")

    response = _json_request(endpoint.rstrip("/") + "/api/chat", {
        "model": MODEL,
        "stream": False,
        "think": False,
        "messages": [{
            "role": "user",
            "content": "Reply with exactly: ORCA_LOCAL_INFERENCE_OK",
        }],
        "options": {"temperature": 0, "num_predict": 24},
    })
    message = response.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if response.get("done") is not True or response.get("model") != MODEL:
        raise ProbeError("ollama_inference_not_completed")
    if not isinstance(content, str) or not content.strip():
        raise ProbeError("ollama_inference_response_empty")

    return {
        "schema": SCHEMA,
        "repository": repository,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "base_sha": base_sha,
        "provider": "ollama",
        "model": MODEL,
        "endpoint": endpoint,
        "model_digest": digest,
        "local_inference_verified": True,
        "response_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "response_length": len(content),
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }


def main() -> int:
    proof = run_probe(
        repository=os.environ.get("GITHUB_REPOSITORY", ""),
        run_id=os.environ.get("GITHUB_RUN_ID", ""),
        run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""),
        base_sha=os.environ.get("GITHUB_SHA", ""),
        endpoint=os.environ.get("RSI_LOCAL_MODEL_BASE_URL", ENDPOINT),
    )
    path = Path(os.environ.get(
        "ORCA_LOCAL_INFERENCE_PROOF_PATH",
        "/tmp/orca-local-inference-proof.json",
    ))
    path.write_text(json.dumps(proof, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": "PASS",
        "schema": SCHEMA,
        "model": MODEL,
        "model_digest": proof["model_digest"],
        "response_sha256": proof["response_sha256"],
        "proof_path": str(path),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

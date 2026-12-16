"""Run three concurrent, tool-free LFM3 streaming generations against loopback Ollama."""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import threading
import time
import urllib.parse
import urllib.request

MODEL = "lfm3:1.7b-qad-q4_0"
WORKERS = ("worker-a", "worker-b", "worker-c")
REQUEST_TIMEOUT_SECONDS = 300


def _ollama_url() -> str:
    raw = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434").strip()
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("ollama_must_be_loopback_http")
    if parsed.path not in {"", "/"} or parsed.username or parsed.password:
        raise ValueError("ollama_endpoint_invalid")
    if parsed.query or parsed.fragment:
        raise ValueError("ollama_endpoint_invalid")
    return raw.rstrip("/") + "/api/chat"


def _request_worker(worker_id: str, endpoint: str, start_barrier: threading.Barrier) -> dict:
    marker = "LFM3_" + worker_id.upper().replace("-", "_") + "_OK"
    payload = {
        "model": MODEL,
        "stream": True,
        "messages": [
            {
                "role": "system",
                "content": "You are an inference canary. Do not use tools. Reply with the exact marker requested.",
            },
            {
                "role": "user",
                "content": "Reply with exactly this marker and nothing else: " + marker,
            },
        ],
        "options": {"temperature": 0, "num_predict": 48},
        "keep_alive": "5m",
    }
    start_barrier.wait(timeout=15)
    request_started = time.monotonic()
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    content_parts = []
    first_token_started = None
    generation_finished = None
    metrics = {}
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        while True:
            line = response.readline(1_000_000)
            if not line:
                break
            if not line.strip():
                continue
            decoded = json.loads(line.decode("utf-8"))
            if decoded.get("error"):
                raise RuntimeError("ollama_stream_error:" + worker_id)
            piece = decoded.get("message", {}).get("content", "")
            if piece:
                if first_token_started is None:
                    first_token_started = time.monotonic()
                content_parts.append(piece)
            if decoded.get("done") is True:
                generation_finished = time.monotonic()
                metrics = {
                    key: decoded[key]
                    for key in ("total_duration", "load_duration", "prompt_eval_count", "eval_count")
                    if key in decoded
                }
                break
    request_finished = time.monotonic()
    content = "".join(content_parts)
    if first_token_started is None or generation_finished is None:
        raise RuntimeError("ollama_stream_incomplete:" + worker_id)
    if marker not in content:
        raise RuntimeError("worker_marker_missing:" + worker_id)
    return {
        "worker_id": worker_id,
        "status": "PASS",
        "marker_verified": True,
        "request_duration_ms": round((request_finished - request_started) * 1000, 1),
        "generation_started": first_token_started,
        "generation_finished": generation_finished,
        "generation_duration_ms": round((generation_finished - first_token_started) * 1000, 1),
        "response_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "ollama_metrics": metrics,
    }


def _maximum_stream_overlap(rows: list[dict]) -> int:
    events = []
    for row in rows:
        events.append((row["generation_started"], 1))
        events.append((row["generation_finished"], -1))
    active = maximum = 0
    for _, delta in sorted(events, key=lambda item: (item[0], item[1])):
        active += delta
        maximum = max(maximum, active)
    return maximum


def run_canary() -> dict:
    endpoint = _ollama_url()
    barrier = threading.Barrier(len(WORKERS))
    rows = []
    failures = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(WORKERS)) as pool:
        futures = {
            pool.submit(_request_worker, worker_id, endpoint, barrier): worker_id
            for worker_id in WORKERS
        }
        for future, worker_id in futures.items():
            try:
                rows.append(future.result(timeout=REQUEST_TIMEOUT_SECONDS + 20))
            except Exception as exc:
                failures.append({"worker_id": worker_id, "reason_code": type(exc).__name__})
    rows.sort(key=lambda row: row["worker_id"])
    maximum = _maximum_stream_overlap(rows)
    passed = len(rows) == len(WORKERS) and not failures and maximum == len(WORKERS)
    return {
        "status": "PASS" if passed else "FAIL",
        "model": MODEL,
        "worker_count": len(WORKERS),
        "passed_workers": len(rows),
        "max_concurrent_streams": maximum,
        "workers": [
            {key: value for key, value in row.items()
             if key not in {"generation_started", "generation_finished"}}
            for row in rows
        ],
        "failures": failures,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
    }


if __name__ == "__main__":
    result = run_canary()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    raise SystemExit(0 if result["status"] == "PASS" else 1)

"""Run three concurrent, tool-free LFM3 inference requests against loopback Ollama."""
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
REQUEST_TIMEOUT_SECONDS = 120


def _ollama_url() -> str:
    raw = os.environ.get("OLLAMA_HOST", "127.0.0.1:11434").strip()
    if "://" not in raw:
        raw = "http://" + raw
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("ollama_must_be_loopback_http")
    if parsed.path not in {"", "/"} or parsed.username or parsed.password:
        raise ValueError("ollama_endpoint_invalid")
    return raw.rstrip("/") + "/api/chat"


def _request_worker(worker_id: str, endpoint: str, start_barrier: threading.Barrier) -> dict:
    marker = "LFM3_" + worker_id.upper().replace("-", "_") + "_OK"
    payload = {
        "model": MODEL,
        "stream": False,
        "messages": [
            {
                "role": "system",
                "content": "You are an inference canary. Do not use tools. Reply with the exact marker requested.",
            },
            {"role": "user", "content": "Reply with exactly this marker and nothing else: " + marker},
        ],
        "options": {"temperature": 0, "num_predict": 48},
        "keep_alive": "5m",
    }
    start_barrier.wait(timeout=15)
    started = time.monotonic()
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        decoded = json.loads(response.read(1_000_000).decode("utf-8"))
    finished = time.monotonic()
    content = decoded.get("message", {}).get("content", "")
    if not isinstance(content, str) or marker not in content:
        raise RuntimeError("worker_marker_missing:" + worker_id)
    return {
        "worker_id": worker_id,
        "status": "PASS",
        "marker_verified": True,
        "started": started,
        "finished": finished,
        "duration_ms": round((finished - started) * 1000, 1),
        "response_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
    }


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
        for future, worker_id in ((future, futures[future]) for future in futures):
            try:
                rows.append(future.result(timeout=REQUEST_TIMEOUT_SECONDS + 20))
            except Exception as exc:
                failures.append({"worker_id": worker_id, "reason_code": type(exc).__name__})
    rows.sort(key=lambda row: row["worker_id"])
    events = []
    for row in rows:
        events.append((row["started"], 1))
        events.append((row["finished"], -1))
    active = maximum = 0
    for _, delta in sorted(events, key=lambda item: (item[0], item[1])):
        active += delta
        maximum = max(maximum, active)
    passed = len(rows) == len(WORKERS) and not failures and maximum == len(WORKERS)
    return {
        "status": "PASS" if passed else "FAIL",
        "model": MODEL,
        "worker_count": len(WORKERS),
        "passed_workers": len(rows),
        "max_in_flight_requests": maximum,
        "workers": [
            {key: value for key, value in row.items() if key not in {"started", "finished"}}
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

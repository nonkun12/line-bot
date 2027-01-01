"""Measure interleaved LFM3 response-stream progress against loopback Ollama.

A PASS proves interleaved HTTP stream progress only; it does not prove Ollama's
internal model kernels execute in parallel.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

MODEL = "lfm3:1.7b-qad-q4_0"
WORKERS = ("worker-a", "worker-b", "worker-c")
REQUEST_TIMEOUT_SECONDS = 300
PROGRESS_WINDOW_SECONDS = 1.5
MIN_CHUNKS_PER_WORKER_IN_WINDOW = 3


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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


def _max_interleaved_progress_cycles(events: list[tuple[float, str]], window: float) -> int:
    """Maximum per-worker progress rounds in a window after collapsing adjacent chunks.

    A serialized server emits one contiguous run per worker and therefore scores
    one cycle, even when all three short generations fit inside the window.
    """
    ordered = sorted(events)
    maximum = 0
    for right, (end_time, _worker_id) in enumerate(ordered):
        left = right
        while left > 0 and end_time - ordered[left - 1][0] <= window:
            left -= 1
        run_counts = {worker: 0 for worker in WORKERS}
        previous_worker = None
        for _timestamp, worker_id in ordered[left:right + 1]:
            if worker_id != previous_worker:
                run_counts[worker_id] += 1
                previous_worker = worker_id
        cycles = min(run_counts.values())
        maximum = max(maximum, cycles)
    return maximum


def _request_worker(worker_id: str, endpoint: str, start_barrier: threading.Barrier) -> dict:
    marker = "LFM3_" + worker_id.upper().replace("-", "_") + "_OK"
    payload = {
        "model": MODEL,
        "stream": True,
        "messages": [
            {
                "role": "system",
                "content": "You are an inference canary. Do not use tools. Do not explain.",
            },
            {
                "role": "user",
                "content": (
                    "Output the exact marker " + marker +
                    " followed by at least 64 repetitions of the word ORBIT, "
                    "space-separated. Do not stop early."
                ),
            },
        ],
        "think": False,
        "options": {"temperature": 0, "num_predict": 160},
        "keep_alive": "5m",
    }
    start_barrier.wait(timeout=15)
    request_started = time.monotonic()
    deadline = request_started + REQUEST_TIMEOUT_SECONDS
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    content_parts: list[str] = []
    chunk_times: list[float] = []
    generation_finished = None
    metrics = {}
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
    )
    with opener.open(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("worker_deadline_exceeded:" + worker_id)
            response.fp.raw._sock.settimeout(remaining)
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
                content_parts.append(piece)
                chunk_times.append(time.monotonic())
            if decoded.get("done") is True:
                generation_finished = time.monotonic()
                metrics = {
                    key: decoded[key]
                    for key in ("total_duration", "load_duration", "prompt_eval_count", "eval_count", "done_reason")
                    if key in decoded
                }
                break
    request_finished = time.monotonic()
    content = "".join(content_parts)
    if generation_finished is None:
        raise RuntimeError("ollama_stream_incomplete:" + worker_id)
    if marker not in content.split():
        raise RuntimeError("worker_marker_missing:" + worker_id)
    if len(chunk_times) < MIN_CHUNKS_PER_WORKER_IN_WINDOW:
        raise RuntimeError("insufficient_stream_chunks:" + worker_id)
    return {
        "worker_id": worker_id,
        "status": "PASS",
        "marker_verified": True,
        "request_duration_ms": round((request_finished - request_started) * 1000, 1),
        "generation_duration_ms": round((generation_finished - chunk_times[0]) * 1000, 1),
        "chunk_times": chunk_times,
        "chunk_count": len(chunk_times),
        "response_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "ollama_metrics": metrics,
    }


def run_canary() -> dict:
    endpoint = _ollama_url()
    barrier = threading.Barrier(len(WORKERS))
    rows = []
    failures = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(WORKERS)) as pool:
        submitted_at = time.monotonic()
        futures = {
            pool.submit(_request_worker, worker_id, endpoint, barrier): worker_id
            for worker_id in WORKERS
        }
        done, pending = concurrent.futures.wait(
            futures, timeout=REQUEST_TIMEOUT_SECONDS + 20
        )
        for future in done:
            worker_id = futures[future]
            try:
                rows.append(future.result())
            except Exception as exc:
                if isinstance(exc, urllib.error.HTTPError):
                    reason_code = "HTTP_" + str(exc.code)
                elif isinstance(exc, TimeoutError):
                    reason_code = "WorkerTimeout"
                elif isinstance(exc, RuntimeError) and ":" in str(exc):
                    reason_code = str(exc).split(":", 1)[0]
                else:
                    reason_code = type(exc).__name__
                failures.append({
                    "worker_id": worker_id,
                    "reason_code": reason_code,
                    "elapsed_ms": round((time.monotonic() - submitted_at) * 1000, 1),
                })
        for future in pending:
            future.cancel()
            failures.append({
                "worker_id": futures[future],
                "reason_code": "OverallDeadlineExceeded",
                "elapsed_ms": round((time.monotonic() - submitted_at) * 1000, 1),
            })
    rows.sort(key=lambda row: row["worker_id"])
    events = [
        (timestamp, row["worker_id"])
        for row in rows
        for timestamp in row["chunk_times"]
    ]
    max_interleaved_cycles = _max_interleaved_progress_cycles(events, PROGRESS_WINDOW_SECONDS)
    passed = (
        len(rows) == len(WORKERS)
        and not failures
        and max_interleaved_cycles >= MIN_CHUNKS_PER_WORKER_IN_WINDOW
    )
    return {
        "status": "PASS" if passed else "FAIL",
        "evidence_level": "L2_interleaved_http_stream_progress",
        "model": MODEL,
        "worker_count": len(WORKERS),
        "passed_workers": len(rows),
        "max_interleaved_progress_cycles": max_interleaved_cycles,
        "progress_window_seconds": PROGRESS_WINDOW_SECONDS,
        "minimum_chunks_per_worker_in_window": MIN_CHUNKS_PER_WORKER_IN_WINDOW,
        "workers": [
            {key: value for key, value in row.items() if key != "chunk_times"}
            for row in rows
        ],
        "failures": failures,
        "execution_authorized": False,
        "patch_authorized": False,
        "merge_deploy_authorized": False,
        "internal_model_parallelism_proven": False,
    }


if __name__ == "__main__":
    result = run_canary()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    raise SystemExit(0 if result["status"] == "PASS" else 1)

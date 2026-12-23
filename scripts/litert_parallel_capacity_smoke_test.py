"""Measure three isolated LiteRT-LM worker processes on hosted CPU.

This is an inference-capacity test only: each child loads its own Engine, sends
one bounded prompt, and exits. It does not access queues, task admission, or
repository files.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

WORKER_COUNT = 3
TIMEOUT_SECONDS = 300


def _rss_kib(pid: int) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _worker(worker_id: int) -> int:
    from core.local_model_client import create_local_model_client_from_env

    expected = f"GEMMA_WORKER_{worker_id}_OK"
    client = create_local_model_client_from_env()
    try:
        response = client.chat.completions.create(
            model=client.model,
            messages=[
                {"role": "system", "content": f"Reply with exactly {expected} and no other text."},
                {"role": "user", "content": f"Independent worker {worker_id} concurrency capacity check."},
            ],
            temperature=0.0,
            max_completion_tokens=24,
        )
        answer = response.choices[0].message.content.strip()
        if expected not in answer:
            print(json.dumps({"worker": worker_id, "status": "FAIL", "reason": "unexpected_response"}))
            return 1
        print(json.dumps({"worker": worker_id, "status": "PASS", "response_chars": len(answer)}))
        return 0
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        return _worker(int(sys.argv[2]))

    required = ("RSI_LOCAL_MODEL_PATH", "RSI_LOCAL_MODEL_NAME")
    if any(not os.environ.get(key) for key in required):
        print("GEMMA_PARALLEL=BLOCKED reason=model_configuration_missing")
        return 2

    command = [sys.executable, __file__, "--worker"]
    started = time.monotonic()
    children = [
        subprocess.Popen(
            command + [str(worker_id)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=os.environ.copy(),
        )
        for worker_id in range(1, WORKER_COUNT + 1)
    ]
    peak_aggregate_rss_kib = 0
    deadline = started + TIMEOUT_SECONDS
    while any(child.poll() is None for child in children):
        aggregate = sum(_rss_kib(child.pid) for child in children if child.poll() is None)
        peak_aggregate_rss_kib = max(peak_aggregate_rss_kib, aggregate)
        if time.monotonic() > deadline:
            for child in children:
                if child.poll() is None:
                    child.kill()
            break
        time.sleep(0.1)

    results = []
    for worker_id, child in enumerate(children, start=1):
        try:
            stdout, stderr = child.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            stdout, stderr = child.communicate()
        parsed = None
        for line in reversed(stdout.splitlines()):
            try:
                candidate = json.loads(line)
                if candidate.get("worker") == worker_id:
                    parsed = candidate
                    break
            except (json.JSONDecodeError, AttributeError):
                continue
        results.append({
            "worker": worker_id,
            "exit_code": child.returncode,
            "status": parsed.get("status") if parsed else "FAIL",
            "reason": parsed.get("reason") if parsed else ("timeout_or_no_result" if child.returncode is None else "worker_failed"),
        })

    elapsed = time.monotonic() - started
    passed = sum(item["status"] == "PASS" and item["exit_code"] == 0 for item in results)
    summary = {
        "workers": WORKER_COUNT,
        "passed": passed,
        "failed": WORKER_COUNT - passed,
        "wall_seconds": round(elapsed, 2),
        "peak_aggregate_worker_rss_mib": round(peak_aggregate_rss_kib / 1024, 1),
        "results": results,
    }
    print("GEMMA_PARALLEL=" + ("PASS" if passed == WORKER_COUNT else "FAIL") + " " +
          json.dumps(summary, sort_keys=True))
    return 0 if passed == WORKER_COUNT else 1


if __name__ == "__main__":
    raise SystemExit(main())

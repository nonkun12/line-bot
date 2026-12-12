"""Measure real LFM3 prompt-evaluation savings versus ARC overhead via local Ollama.

This is a controlled model benchmark on a GitHub-hosted runner. It does not
connect to production Loop state or use a paid provider.
"""
from __future__ import annotations

import json
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from onecomp import CompactionConfig, CompactionRunner

MODEL = "lfm3:1.7b-qad-q4_0"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
ROUNDS = 5
OBSERVATIONS = 2
LINES_PER_OBSERVATION = 24
NUM_CTX = 8_192
SYSTEM_PROMPT = (
    "You are a benchmark worker. Read the supplied diagnostic context and "
    "respond with exactly OK. Do not execute actions."
)


def fixture(index: int) -> str:
    lines = [
        f"LOOP_LFM3_AB_FIXTURE={index} source=synthetic-redacted",
        "COMPONENT=worker",
        "PHASE=validation",
        "DIAGNOSTIC_CLASS=boundary-test",
    ]
    lines.extend(
        f"step={n:04d} component=worker phase=validation result=PASS "
        f"detail=deterministic-redacted-output fixture={index}"
        for n in range(LINES_PER_OBSERVATION)
    )
    lines.extend(("CREDENTIALS=OMITTED", "TOKENS=OMITTED", "SECRETS=OMITTED"))
    return "\n".join(lines) + "\n"


def call_ollama(messages: list[dict]) -> dict:
    payload = {
        "model": MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
        "stream": False,
        "keep_alive": "10m",
        "think": False,
        "options": {
            "num_ctx": NUM_CTX,
            "num_predict": 128,
            "temperature": 0,
        },
    }
    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[-1000:]
        raise SystemExit(f"ollama_request_failed:{exc.code}:{detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise SystemExit(f"ollama_unavailable:{exc}") from exc

    if result.get("done") is not True:
        raise SystemExit("ollama_response_not_complete")
    if not isinstance(result.get("prompt_eval_count"), int):
        raise SystemExit("ollama_prompt_eval_count_missing")
    if not isinstance(result.get("prompt_eval_duration"), int):
        raise SystemExit("ollama_prompt_eval_duration_missing")
    message = result.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str) or not message["content"].strip():
        raise SystemExit(f"ollama_assistant_content_empty:done_reason={result.get('done_reason')}")
    return result


def median(values: list[float]) -> float:
    return statistics.median(values)


def main() -> int:
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_lfm3_benchmark")

    payloads = [fixture(i) for i in range(OBSERVATIONS)]
    raw_messages = [{"role": "user", "content": payload} for payload in payloads]

    with tempfile.TemporaryDirectory(prefix="onecomp-lfm3-ab-") as tmp:
        config = CompactionConfig.persistent(
            str(Path(tmp) / "archive.sqlite3"),
            keep_recent=1,
            inline_max_chars=512,
            citation_head_chars=96,
            citation_tail_chars=96,
            max_recall_units=8_192,
        )
        with CompactionRunner(config) as compactor:
            records = [
                compactor.record_observation(
                    command=f"lfm3-ab-fixture-{index}",
                    content=payload,
                    source_key=f"lfm3-ab-{index}",
                    returncode=0,
                    tags=["loop", "synthetic", "redacted", "lfm3-ab"],
                )
                for index, payload in enumerate(payloads)
            ]
            arc_messages = [
                compactor.make_observation_message(record) for record in records
            ]
            compacted_messages = compactor.compact(arc_messages)
            for record, expected in zip(records, payloads, strict=True):
                recalled = compactor.handle_action(f"_recall §{record.obs_id}")
                if recalled is None or not recalled.exact or recalled.body != expected:
                    raise SystemExit("lfm3_ab_exact_recall_failed")

        # Warm the model with a tiny request; exclude model-load time.
        warmup = call_ollama([{"role": "user", "content": "warmup"}])
        if warmup["prompt_eval_count"] <= 0:
            raise SystemExit("ollama_warmup_not_evaluated")

        raw_prompt_ms: list[float] = []
        arc_prompt_ms: list[float] = []
        raw_total_ms: list[float] = []
        arc_total_ms: list[float] = []
        raw_tokens: list[int] = []
        arc_tokens: list[int] = []

        # Alternate request order to reduce warm-up and thermal bias.
        for round_index in range(ROUNDS):
            order = (
                [("raw", raw_messages), ("arc", compacted_messages)]
                if round_index % 2 == 0
                else [("arc", compacted_messages), ("raw", raw_messages)]
            )
            for label, messages in order:
                result = call_ollama(messages)
                prompt_ms = result["prompt_eval_duration"] / 1_000_000
                total_ms = result["total_duration"] / 1_000_000
                if label == "raw":
                    raw_prompt_ms.append(prompt_ms)
                    raw_total_ms.append(total_ms)
                    raw_tokens.append(result["prompt_eval_count"])
                else:
                    arc_prompt_ms.append(prompt_ms)
                    arc_total_ms.append(total_ms)
                    arc_tokens.append(result["prompt_eval_count"])

    raw_prompt = median(raw_prompt_ms)
    arc_prompt = median(arc_prompt_ms)
    raw_total = median(raw_total_ms)
    arc_total = median(arc_total_ms)
    token_reduction = 100.0 * (1 - median(arc_tokens) / median(raw_tokens))
    prompt_time_reduction = 100.0 * (1 - arc_prompt / raw_prompt)
    total_time_reduction = 100.0 * (1 - arc_total / raw_total)

    print("ONECOMP_LFM3_MODEL_AB=PASS")
    print(f"MODEL={MODEL}")
    print(f"ROUNDS={ROUNDS}")
    print(f"NUM_CTX={NUM_CTX}")
    print(f"RAW_PROMPT_TOKENS_MEDIAN={median(raw_tokens):.0f}")
    print(f"ARC_PROMPT_TOKENS_MEDIAN={median(arc_tokens):.0f}")
    print(f"PROMPT_TOKEN_REDUCTION_PERCENT={token_reduction:.2f}")
    print(f"RAW_PROMPT_EVAL_MEDIAN_MS={raw_prompt:.3f}")
    print(f"ARC_PROMPT_EVAL_MEDIAN_MS={arc_prompt:.3f}")
    print(f"PROMPT_EVAL_TIME_REDUCTION_PERCENT={prompt_time_reduction:.2f}")
    print(f"RAW_TOTAL_MEDIAN_MS={raw_total:.3f}")
    print(f"ARC_TOTAL_MEDIAN_MS={arc_total:.3f}")
    print(f"TOTAL_TIME_REDUCTION_PERCENT={total_time_reduction:.2f}")
    print("EXACT_RECALL_BEFORE_INFERENCE=PASS")
    print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

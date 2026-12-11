"""End-to-end ARC A/B using a sanitized task packet from a real Loop run.

The fixture is reconstructed from allowlisted fields in Actions artifact
48733893219. IDs, fingerprints, and commit hashes are omitted. It measures
archive/compact/exact-recall overhead plus actual local LFM3 inference; it
does not connect to or modify production Loop state.
"""
from __future__ import annotations

import importlib.metadata
import json
import statistics
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from onecomp import CompactionConfig, CompactionRunner

EXPECTED_VERSION = "1.5.0"
MODEL = "lfm3:1.7b-qad-q4_0"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
ROUNDS = 5
NUM_CTX = 8_192
SYSTEM_PROMPT = (
    "You are a read-only benchmark worker. Read the supplied historical task "
    "record and respond with exactly OK. Do not execute or recommend actions."
)

# Exact task instruction from the real run, with run/task identifiers omitted.
TASK_INSTRUCTION = """tests/test_recovery_rag_state.py の末尾に、main (scripts/recovery_rag_state.py:113) の境界条件を検証する新しいpytest test関数を1つだけ追記してください。作業前に既存テスト・fixture・間接カバレッジを確認し、重複または不確実ならファイルを変更せずNO_CHANGEとして理由を報告してください。既存の関数・assert・fixture・parametrize・classは変更、削除、改名、移動禁止。変更可能なのは指定テストファイル1つだけで、実装コード・workflow・catalog・stateは禁止。ネットワーク、シークレット、外部プロセス、マージ、デプロイは禁止。テストは決定的かつローカルで完結させ、ファイル操作が必要ならpytestのtmp_path内に限定してください。"""

POLICY_OBSERVATION = """REAL_LOOP_RUN=48733893219
POLICY_VERSION=test-only-append-v1
ADMISSION_STATUS=POLICY_ADMITTED
EXECUTION_SCOPE=one_test_file_append_only
ADMITTED_ALLOWED_PATH=tests/test_recovery_rag_state.py
LOCAL_MODEL_PROVIDER=ollama
LOCAL_MODEL=lfm3:1.7b-qad-q4_0
LOCAL_MODEL_INFERENCE_VERIFIED=true
MAX_TASKS_PER_CYCLE=1
DURABLE_STATE_MODIFIED=false
PERSISTENT_CATALOG_MODIFIED=false
HELD_TASKS_RESUMED=false
EXECUTION_APPROVAL_GATE=PASS
EXECUTION_APPROVAL_SCOPE=run_local_test_policy
"""

RESULT_OBSERVATION = """TASK_STATUS=FAIL
FAILURE_REASON=task_runtime_failed
FAILURE_CODE=invalid_task
PRODUCED_COMMIT=false
PRODUCED_SHA_EQUALS_BASE_SHA=true
REA_GATE=PASS
REA_MODE=OBSERVE_ONLY
REA_FINDINGS=0
REA_EXECUTION_AUTHORIZED=false
REA_PATCH_AUTHORIZED=false
REA_HOLD_CLEAR_AUTHORIZED=false
REA_MERGE_DEPLOY_AUTHORIZED=false
RECOVERY_AI_STATUS=FAIL
RECOVERY_AI_DECISION=HOLD
RECOVERY_AI_REASON=non_repairable_failure
RECOVERY_AI_REQUIRES_HUMAN=true
CONTROL_TOWER_PHASE=STOP
CONTROL_TOWER_NEXT_ACTION=HOLD_FOR_REVIEW
CONTROL_TOWER_REPAIR_EXECUTED=false
QUEUE_PROGRESS=0/1
"""

OBSERVATIONS = [
    ("historical-task-instruction", TASK_INSTRUCTION),
    ("historical-policy-admission", POLICY_OBSERVATION),
    ("historical-task-result", RESULT_OBSERVATION),
]


def call_ollama(messages: list[dict]) -> dict:
    payload = {
        "model": MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
        "stream": False,
        "keep_alive": "10m",
        "options": {"num_ctx": NUM_CTX, "num_predict": 1, "temperature": 0},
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
    if not all(isinstance(result.get(k), int) for k in ("prompt_eval_count", "prompt_eval_duration", "total_duration")):
        raise SystemExit("ollama_timing_fields_missing")
    return result


def median(values: list[float]) -> float:
    return statistics.median(values)


def main() -> int:
    version = importlib.metadata.version("onecomp")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"unexpected_onecomp_version:{version}")
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_real_task_benchmark")

    raw_messages = [
        {"role": "user", "content": f"[{name}]\n{body}"}
        for name, body in OBSERVATIONS
    ]
    raw_chars = sum(len(m["content"]) for m in raw_messages)

    with tempfile.TemporaryDirectory(prefix="onecomp-real-task-ab-") as tmp:
        config = CompactionConfig.persistent(
            str(Path(tmp) / "archive.sqlite3"),
            keep_recent=1,
            inline_max_chars=384,
            citation_head_chars=96,
            citation_tail_chars=96,
            max_recall_units=8_192,
        )
        with CompactionRunner(config) as compactor:
            # Warm both exact request shapes before collecting measurements.
            # A tiny generic warmup alone can leave the first full-context request
            # paying model/prompt-cache setup cost and bias one side of the A/B.
            raw_warmup = call_ollama(raw_messages)
            arc_warmup = call_ollama([
                {"role": "user", "content": f"[warmup-{name}]\n{body}"}
                for name, body in OBSERVATIONS
            ])
            if raw_warmup["prompt_eval_count"] <= 0 or arc_warmup["prompt_eval_count"] <= 0:
                raise SystemExit("ollama_context_warmup_not_evaluated")

            raw_prompt_tokens: list[int] = []
            arc_prompt_tokens: list[int] = []
            raw_model_ms: list[float] = []
            arc_model_ms: list[float] = []
            raw_ollama_total_ms: list[float] = []
            arc_ollama_total_ms: list[float] = []
            raw_prompt_eval_ms: list[float] = []
            arc_prompt_eval_ms: list[float] = []
            raw_load_ms: list[float] = []
            arc_load_ms: list[float] = []
            arc_prep_ms: list[float] = []
            arc_total_ms: list[float] = []

            for round_index in range(ROUNDS):
                order = ("raw", "arc") if round_index % 2 == 0 else ("arc", "raw")
                for label in order:
                    if label == "raw":
                        # Match ARC cache behavior: each ARC round has unique observation IDs,
                        # so make each RAW prompt unique too and prevent warm-prefix cache hits.
                        round_messages = [dict(message) for message in raw_messages]
                        round_messages[0]["content"] = f"[ab-round-{round_index}]\\n" + round_messages[0]["content"]
                        started = time.perf_counter()
                        result = call_ollama(round_messages)
                        elapsed_ms = (time.perf_counter() - started) * 1000
                        raw_prompt_tokens.append(result["prompt_eval_count"])
                        raw_model_ms.append(elapsed_ms)
                        raw_ollama_total_ms.append(result["total_duration"] / 1_000_000)
                        raw_prompt_eval_ms.append(result["prompt_eval_duration"] / 1_000_000)
                        raw_load_ms.append(result.get("load_duration", 0) / 1_000_000)
                        continue

                    prep_started = time.perf_counter()
                    records = [
                        compactor.record_observation(
                            command=name,
                            content=body,
                            source_key=f"real-task-ab-{round_index}-{index}",
                            returncode=1 if name.endswith("result") else 0,
                            tags=["loop", "real-run", "sanitized", "task-packet"],
                        )
                        for index, (name, body) in enumerate(OBSERVATIONS)
                    ]
                    messages = [compactor.make_observation_message(record) for record in records]
                    compacted = compactor.compact(messages)
                    for record, (_, expected) in zip(records, OBSERVATIONS, strict=True):
                        recalled = compactor.handle_action(f"_recall §{record.obs_id}")
                        if recalled is None or not recalled.exact or recalled.body != expected:
                            raise SystemExit("real_task_exact_recall_failed")
                    prep_ms = (time.perf_counter() - prep_started) * 1000
                    visible_chars = sum(len(str(m.get("content", ""))) for m in compacted)
                    if visible_chars >= raw_chars:
                        raise SystemExit("real_task_arc_no_model_visible_reduction")

                    model_started = time.perf_counter()
                    result = call_ollama(compacted)
                    model_ms = (time.perf_counter() - model_started) * 1000
                    arc_prompt_tokens.append(result["prompt_eval_count"])
                    arc_model_ms.append(model_ms)
                    arc_ollama_total_ms.append(result["total_duration"] / 1_000_000)
                    arc_prompt_eval_ms.append(result["prompt_eval_duration"] / 1_000_000)
                    arc_load_ms.append(result.get("load_duration", 0) / 1_000_000)
                    arc_prep_ms.append(prep_ms)
                    arc_total_ms.append(prep_ms + model_ms)

            raw_model = median(raw_model_ms)
            arc_model = median(arc_model_ms)
            arc_end_to_end = median(arc_total_ms)
            raw_tokens = median(raw_prompt_tokens)
            arc_tokens = median(arc_prompt_tokens)
            print("ONECOMP_REAL_LOOP_TASK_AB=PASS")
            print(f"ONECOMP_VERSION={version}")
            print(f"SOURCE_ACTIONS_RUN=48733893219")
            print(f"MODEL={MODEL}")
            print(f"ROUNDS={ROUNDS}")
            print(f"RAW_CONTEXT_CHARS={raw_chars}")
            print(f"RAW_PROMPT_TOKENS_MEDIAN={raw_tokens:.0f}")
            print(f"ARC_PROMPT_TOKENS_MEDIAN={arc_tokens:.0f}")
            print(f"PROMPT_TOKEN_REDUCTION_PERCENT={100.0 * (1 - arc_tokens / raw_tokens):.2f}")
            print(f"RAW_MODEL_REQUEST_WALL_MEDIAN_MS={raw_model:.3f}")
            print(f"ARC_MODEL_REQUEST_WALL_MEDIAN_MS={arc_model:.3f}")
            print(f"RAW_OLLAMA_TOTAL_MEDIAN_MS={median(raw_ollama_total_ms):.3f}")
            print(f"ARC_OLLAMA_TOTAL_MEDIAN_MS={median(arc_ollama_total_ms):.3f}")
            print(f"RAW_PROMPT_EVAL_MEDIAN_MS={median(raw_prompt_eval_ms):.3f}")
            print(f"ARC_PROMPT_EVAL_MEDIAN_MS={median(arc_prompt_eval_ms):.3f}")
            print(f"RAW_MODEL_LOAD_MEDIAN_MS={median(raw_load_ms):.3f}")
            print(f"ARC_MODEL_LOAD_MEDIAN_MS={median(arc_load_ms):.3f}")
            print(f"RAW_MODEL_REQUEST_WALL_SAMPLES_MS={','.join(f'{v:.3f}' for v in raw_model_ms)}")
            print(f"ARC_MODEL_REQUEST_WALL_SAMPLES_MS={','.join(f'{v:.3f}' for v in arc_model_ms)}")
            print(f"ARC_ARCHIVE_COMPACT_RECALL_MEDIAN_MS={median(arc_prep_ms):.3f}")
            print(f"ARC_END_TO_END_MEDIAN_MS={arc_end_to_end:.3f}")
            print(f"END_TO_END_TIME_REDUCTION_PERCENT={100.0 * (1 - arc_end_to_end / raw_model):.2f}")
            print("ALL_REAL_TASK_OBSERVATIONS_EXACT_RECALL=PASS")
            print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

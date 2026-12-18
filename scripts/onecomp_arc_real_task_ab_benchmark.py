"""End-to-end ARC A/B over five strictly allowlisted diagnostic packets.

Only target_file, target_symbol, and diagnostic_class are retained. Task
instructions, policy/admission data, task results, approval/REA/HOLD state,
identifiers, credentials, and raw logs are never loaded into the benchmark.
This benchmark does not connect to or modify production Loop state.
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
ROUNDS_PER_PACKET = 5
MIN_DISTINCT_PACKETS = 5
NUM_CTX = 8_192
SYSTEM_PROMPT = (
    "You are a read-only benchmark worker. Read the supplied diagnostic "
    "metadata and respond with exactly OK. Do not execute or recommend actions."
)
FIXTURE_PATH = Path(__file__).with_name("onecomp_arc_real_task_packets.json")
OBSERVATION_NAMES = ("diagnostic-target-file", "diagnostic-target-symbol", "diagnostic-class")
ALLOWED_PACKET_FIELDS = {"label", "target_file", "target_symbol", "diagnostic_class"}
FORBIDDEN_MARKERS = (
    "EXECUTION_APPROVAL", "APPROVAL_GATE", "REA_", "RECOVERY_AI",
    "CONTROL_TOWER", "CANDIDATE_ELIGIBLE", "TASK_STATUS", "QUEUE_PROGRESS",
    "POLICY_ADMITTED", "HOLD", "BLOCKED", "nonce", "fingerprint",
    "credential", "secret", "token",
)


def load_packets() -> list[dict[str, str]]:
    raw = FIXTURE_PATH.read_text(encoding="utf-8")
    payload = json.loads(raw)
    if payload.get("version") != 2 or not isinstance(payload.get("packets"), list):
        raise SystemExit("diagnostic_packet_fixture_invalid")
    if any(marker.lower() in raw.lower() for marker in FORBIDDEN_MARKERS):
        raise SystemExit("diagnostic_packet_forbidden_content_detected")
    packets = payload["packets"]
    if len(packets) < MIN_DISTINCT_PACKETS:
        raise SystemExit("diagnostic_packet_count_below_minimum")
    labels = [packet.get("label") for packet in packets]
    target_pairs = {(packet.get("target_file"), packet.get("target_symbol")) for packet in packets}
    if len(set(labels)) != len(labels) or len(target_pairs) < MIN_DISTINCT_PACKETS:
        raise SystemExit("diagnostic_packets_not_distinct")
    for packet in packets:
        if set(packet) != ALLOWED_PACKET_FIELDS:
            raise SystemExit("diagnostic_packet_schema_not_allowlisted")
        if not all(isinstance(packet[key], str) and packet[key].strip() for key in ALLOWED_PACKET_FIELDS):
            raise SystemExit("diagnostic_packet_field_invalid")
        if not packet["target_file"].startswith("tests/") or ".." in packet["target_file"]:
            raise SystemExit("diagnostic_packet_target_path_invalid")
        if not packet["target_symbol"].replace("_", "").isalnum():
            raise SystemExit("diagnostic_packet_symbol_invalid")
        if packet["diagnostic_class"] != "boundary-test":
            raise SystemExit("diagnostic_packet_class_invalid")
    return packets


def call_ollama(messages: list[dict]) -> dict:
    payload = {
        "model": MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}, *messages],
        "stream": False,
        "keep_alive": "10m",
        "think": False,
        "options": {"num_ctx": NUM_CTX, "num_predict": 128, "temperature": 0},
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
    message = result.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise SystemExit("ollama_assistant_content_missing")
    output = message["content"].strip()
    if not output:
        thinking = message.get("thinking")
        thinking_chars = len(thinking) if isinstance(thinking, str) else 0
        raise SystemExit(
            f"ollama_assistant_content_empty:done_reason={result.get('done_reason')}:thinking_chars={thinking_chars}"
        )
    result["_assistant_output"] = output
    if not all(
        isinstance(result.get(key), int)
        for key in ("prompt_eval_count", "prompt_eval_duration", "total_duration")
    ):
        raise SystemExit("ollama_timing_fields_missing")
    return result


def median(values: list[float]) -> float:
    return statistics.median(values)


def build_messages(packet: dict[str, str]) -> list[dict[str, str]]:
    # Model input is constructed only from the explicit non-sensitive allowlist.
    return [
        {"name": OBSERVATION_NAMES[0], "body": f"target_file={packet['target_file']}"},
        {"name": OBSERVATION_NAMES[1], "body": f"target_symbol={packet['target_symbol']}"},
        {"name": OBSERVATION_NAMES[2], "body": f"diagnostic_class={packet['diagnostic_class']}"},
    ]


def main() -> int:
    version = importlib.metadata.version("onecomp")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"unexpected_onecomp_version:{version}")
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_real_task_benchmark")

    packets = load_packets()
    all_raw_tokens: list[int] = []
    all_arc_tokens: list[int] = []
    all_raw_model_ms: list[float] = []
    all_arc_model_ms: list[float] = []
    all_raw_ollama_total_ms: list[float] = []
    all_arc_ollama_total_ms: list[float] = []
    all_raw_prompt_eval_ms: list[float] = []
    all_arc_prompt_eval_ms: list[float] = []
    all_raw_load_ms: list[float] = []
    all_arc_load_ms: list[float] = []
    all_arc_prep_ms: list[float] = []
    all_arc_end_to_end_ms: list[float] = []

    for packet_index, packet in enumerate(packets, start=1):
        observations = build_messages(packet)
        raw_messages = [
            {"role": "user", "content": f"[{item['name']}]\n{item['body']}"}
            for item in observations
        ]
        raw_chars = sum(len(message["content"]) for message in raw_messages)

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
        arc_end_to_end_ms: list[float] = []

        with tempfile.TemporaryDirectory(prefix=f"onecomp-real-task-{packet_index:02d}-") as tmp:
            config = CompactionConfig.persistent(
                str(Path(tmp) / "archive.sqlite3"),
                keep_recent=1,
                inline_max_chars=384,
                citation_head_chars=96,
                citation_tail_chars=96,
                max_recall_units=8_192,
            )
            with CompactionRunner(config) as compactor:
                # Warm both full request shapes before collecting measurements.
                warm_records = [
                    compactor.record_observation(
                        command=item["name"],
                        content=item["body"],
                        source_key=f"warmup-{packet_index}-{index}",
                        returncode=0,
                        tags=["loop", "diagnostic-only", "allowlisted", "task-packet", "warmup"],
                    )
                    for index, item in enumerate(observations)
                ]
                warm_arc_messages = [
                    compactor.make_observation_message(record) for record in warm_records
                ]
                warm_compacted = compactor.compact(warm_arc_messages)
                for record, item in zip(warm_records, observations, strict=True):
                    recalled = compactor.handle_action(f"_recall §{record.obs_id}")
                    if recalled is None or not recalled.exact or recalled.body != item["body"]:
                        raise SystemExit("real_task_warmup_exact_recall_failed")

                raw_warmup = call_ollama(raw_messages)
                arc_warmup = call_ollama(warm_compacted)
                if raw_warmup["prompt_eval_count"] <= 0 or arc_warmup["prompt_eval_count"] <= 0:
                    raise SystemExit("ollama_context_warmup_not_evaluated")
                if raw_warmup["_assistant_output"] != arc_warmup["_assistant_output"]:
                    raise SystemExit("ollama_warmup_output_mismatch")

                for round_index in range(ROUNDS_PER_PACKET):
                    order = ("raw", "arc") if round_index % 2 == 0 else ("arc", "raw")
                    round_outputs: dict[str, str] = {}
                    for label in order:
                        if label == "raw":
                            # Unique prefix per packet/round avoids warm-prefix cache bias.
                            round_messages = [dict(message) for message in raw_messages]
                            round_messages[0]["content"] = (
                                f"[ab-packet-{packet_index}-round-{round_index}]\n"
                                + round_messages[0]["content"]
                            )
                            started = time.perf_counter()
                            result = call_ollama(round_messages)
                            elapsed_ms = (time.perf_counter() - started) * 1000
                            round_outputs["raw"] = result["_assistant_output"]
                            raw_prompt_tokens.append(result["prompt_eval_count"])
                            raw_model_ms.append(elapsed_ms)
                            raw_ollama_total_ms.append(result["total_duration"] / 1_000_000)
                            raw_prompt_eval_ms.append(result["prompt_eval_duration"] / 1_000_000)
                            raw_load_ms.append(result.get("load_duration", 0) / 1_000_000)
                            continue

                        prep_started = time.perf_counter()
                        records = [
                            compactor.record_observation(
                                command=item["name"],
                                content=item["body"],
                                source_key=f"packet-{packet_index}-round-{round_index}-{index}",
                                returncode=0,
                                tags=["loop", "diagnostic-only", "allowlisted", "task-packet"],
                            )
                            for index, item in enumerate(observations)
                        ]
                        messages = [
                            compactor.make_observation_message(record) for record in records
                        ]
                        compacted = compactor.compact(messages)
                        for record, item in zip(records, observations, strict=True):
                            recalled = compactor.handle_action(f"_recall §{record.obs_id}")
                            if recalled is None or not recalled.exact or recalled.body != item["body"]:
                                raise SystemExit("real_task_exact_recall_failed")
                        prep_ms = (time.perf_counter() - prep_started) * 1000
                        visible_chars = sum(
                            len(str(message.get("content", ""))) for message in compacted
                        )
                        model_visible_reduction = visible_chars < raw_chars

                        model_started = time.perf_counter()
                        result = call_ollama(compacted)
                        model_ms = (time.perf_counter() - model_started) * 1000
                        round_outputs["arc"] = result["_assistant_output"]
                        arc_prompt_tokens.append(result["prompt_eval_count"])
                        arc_model_ms.append(model_ms)
                        arc_ollama_total_ms.append(result["total_duration"] / 1_000_000)
                        arc_prompt_eval_ms.append(result["prompt_eval_duration"] / 1_000_000)
                        arc_load_ms.append(result.get("load_duration", 0) / 1_000_000)
                        arc_prep_ms.append(prep_ms)
                        arc_end_to_end_ms.append(prep_ms + model_ms)
                    if round_outputs["raw"] != round_outputs["arc"]:
                        raise SystemExit(
                            f"ollama_raw_arc_output_mismatch:packet={packet_index}:round={round_index}"
                        )

        if len(raw_model_ms) != ROUNDS_PER_PACKET or len(arc_model_ms) != ROUNDS_PER_PACKET:
            raise SystemExit("real_task_ab_round_count_mismatch")
        print(
            f"PACKET_{packet_index:02d}_MODEL_VISIBLE_REDUCTION="
            f"{'true' if model_visible_reduction else 'false'}"
        )
        print(
            f"PACKET_{packet_index:02d}_TOKEN_REDUCTION_PERCENT="
            f"{100.0 * (1 - median(arc_prompt_tokens) / median(raw_prompt_tokens)):.2f}"
        )
        print(
            f"PACKET_{packet_index:02d}_END_TO_END_TIME_REDUCTION_PERCENT="
            f"{100.0 * (1 - median(arc_end_to_end_ms) / median(raw_model_ms)):.2f}"
        )

        all_raw_tokens.extend(raw_prompt_tokens)
        all_arc_tokens.extend(arc_prompt_tokens)
        all_raw_model_ms.extend(raw_model_ms)
        all_arc_model_ms.extend(arc_model_ms)
        all_raw_ollama_total_ms.extend(raw_ollama_total_ms)
        all_arc_ollama_total_ms.extend(arc_ollama_total_ms)
        all_raw_prompt_eval_ms.extend(raw_prompt_eval_ms)
        all_arc_prompt_eval_ms.extend(arc_prompt_eval_ms)
        all_raw_load_ms.extend(raw_load_ms)
        all_arc_load_ms.extend(arc_load_ms)
        all_arc_prep_ms.extend(arc_prep_ms)
        all_arc_end_to_end_ms.extend(arc_end_to_end_ms)

    raw_tokens = median(all_raw_tokens)
    arc_tokens = median(all_arc_tokens)
    raw_model = median(all_raw_model_ms)
    arc_model = median(all_arc_model_ms)
    arc_end_to_end = median(all_arc_end_to_end_ms)

    print("ONECOMP_ALLOWLISTED_DIAGNOSTIC_MULTI_TASK_AB=PASS")
    print(f"MODEL_VISIBLE_REDUCTION={'true' if arc_tokens < raw_tokens else 'false'}")
    print("PERFORMANCE_GAIN_REQUIRED=false; measured benefit is workload-dependent")
    print(f"ONECOMP_VERSION={version}")
    print(f"MODEL={MODEL}")
    print(f"DISTINCT_ALLOWLISTED_DIAGNOSTIC_PACKETS={len(packets)}")
    print(f"ROUNDS_PER_PACKET={ROUNDS_PER_PACKET}")
    print(f"TOTAL_RAW_SAMPLES={len(all_raw_model_ms)}")
    print(f"TOTAL_ARC_SAMPLES={len(all_arc_model_ms)}")
    print(f"RAW_PROMPT_TOKENS_MEDIAN={raw_tokens:.0f}")
    print(f"ARC_PROMPT_TOKENS_MEDIAN={arc_tokens:.0f}")
    print(f"PROMPT_TOKEN_REDUCTION_PERCENT={100.0 * (1 - arc_tokens / raw_tokens):.2f}")
    print(f"RAW_MODEL_REQUEST_WALL_MEDIAN_MS={raw_model:.3f}")
    print(f"ARC_MODEL_REQUEST_WALL_MEDIAN_MS={arc_model:.3f}")
    print(f"RAW_OLLAMA_TOTAL_MEDIAN_MS={median(all_raw_ollama_total_ms):.3f}")
    print(f"ARC_OLLAMA_TOTAL_MEDIAN_MS={median(all_arc_ollama_total_ms):.3f}")
    print(f"RAW_PROMPT_EVAL_MEDIAN_MS={median(all_raw_prompt_eval_ms):.3f}")
    print(f"ARC_PROMPT_EVAL_MEDIAN_MS={median(all_arc_prompt_eval_ms):.3f}")
    print(f"RAW_MODEL_LOAD_MEDIAN_MS={median(all_raw_load_ms):.3f}")
    print(f"ARC_MODEL_LOAD_MEDIAN_MS={median(all_arc_load_ms):.3f}")
    print(f"RAW_MODEL_REQUEST_WALL_SAMPLES_MS={','.join(f'{value:.3f}' for value in all_raw_model_ms)}")
    print(f"ARC_MODEL_REQUEST_WALL_SAMPLES_MS={','.join(f'{value:.3f}' for value in all_arc_model_ms)}")
    print(f"ARC_ARCHIVE_COMPACT_RECALL_MEDIAN_MS={median(all_arc_prep_ms):.3f}")
    print(f"ARC_END_TO_END_MEDIAN_MS={arc_end_to_end:.3f}")
    print(f"END_TO_END_TIME_REDUCTION_PERCENT={100.0 * (1 - arc_end_to_end / raw_model):.2f}")
    print("ALL_ALLOWLISTED_DIAGNOSTIC_OBSERVATIONS_EXACT_RECALL=PASS")
    print("RAW_ARC_MODEL_OUTPUT_EQUIVALENCE=PASS")
    print("ARC_INPUT_ALLOWLIST=label,target_file,target_symbol,diagnostic_class")
    print("SENSITIVE_OPERATIONAL_STATE_INCLUDED=false")
    print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

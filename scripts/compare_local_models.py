"""Run the same bounded prompt suite against two local OpenAI-compatible models."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from openai import OpenAI

CASES = [
    {
        "id": "reasoning_boundary",
        "prompt": "A function accepts integers n >= 0. It returns True when n is divisible by 3 or 5, but not both. Give a concise algorithm and analyze its time and space complexity.",
        "checks": ["3", "5", "time", "space"],
    },
    {
        "id": "python_implementation",
        "prompt": "Write a Python function unique_preserving_order(items) that returns unique items in first-seen order. Include a short explanation and handle unhashable items safely.",
        "checks": ["def unique_preserving_order", "unhashable"],
    },
    {
        "id": "regression_test",
        "prompt": "For a function should_continue(attempts, limit) that continues only while attempts < limit, write exactly three pytest cases covering below, equal, and above the boundary. Include the test code only.",
        "checks": ["def test_", "assert"],
    },
    {
        "id": "failure_analysis",
        "prompt": "A worker exits with code 0 but produces no patch file. Explain why this must not be reported as a successful code change, and give a minimal fail-closed result contract.",
        "checks": ["patch", "fail", "result"],
    },
]

def run_model(label: str, base_url: str, model: str) -> dict:
    client = OpenAI(base_url=base_url, api_key="local", timeout=300.0, max_retries=0)
    rows = []
    for case in CASES:
        start = time.perf_counter()
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": case["prompt"]}],
                temperature=0.0,
                max_tokens=512,
            )
            elapsed = time.perf_counter() - start
            content = response.choices[0].message.content or ""
            normalized = content.casefold()
            rows.append({
                "case": case["id"],
                "status": "PASS" if content.strip() else "FAIL",
                "elapsed_seconds": round(elapsed, 3),
                "response_chars": len(content),
                "check_hits": sum(token.casefold() in normalized for token in case["checks"]),
                "check_total": len(case["checks"]),
                "finish_reason": response.choices[0].finish_reason,
                "response": content[:12000],
            })
        except Exception as exc:
            rows.append({
                "case": case["id"],
                "status": "ERROR",
                "elapsed_seconds": round(time.perf_counter() - start, 3),
                "error_type": type(exc).__name__,
            })
    completed = [row for row in rows if row["status"] == "PASS"]
    return {
        "model_label": label,
        "model": model,
        "completed": len(completed),
        "cases": len(CASES),
        "total_seconds": round(sum(row["elapsed_seconds"] for row in rows), 3),
        "results": rows,
    }

def main() -> int:
    report = {
        "benchmark": "neutrino2-vs-gemma4-bounded-v1",
        "note": "Same prompts and generation limits. Keyword hits are diagnostic only, not semantic grading.",
        "models": [
            run_model("Gemma 4 E2B", os.environ["GEMMA_BASE_URL"], os.environ["GEMMA_MODEL"]),
            run_model("Neutrino-2", os.environ["NEUTRINO_BASE_URL"], os.environ["NEUTRINO_MODEL"]),
        ],
    }
    output = Path(os.environ.get("BENCHMARK_OUTPUT", "model-comparison.json"))
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for item in report["models"]:
        print(f'{item["model_label"]}: {item["completed"]}/{item["cases"]} non-empty; {item["total_seconds"]}s')
        for row in item["results"]:
            print(f'  {row["case"]}: {row["status"]} {row["elapsed_seconds"]}s')
    print(f"REPORT={output}")
    return 0 if all(item["completed"] == item["cases"] for item in report["models"]) else 1

if __name__ == "__main__":
    raise SystemExit(main())

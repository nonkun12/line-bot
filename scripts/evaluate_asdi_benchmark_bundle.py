"""Evaluate a captured ASDI benchmark evidence bundle from JSON."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.asdi_benchmark_evidence import evaluate_benchmark_bundle


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Captured benchmark bundle JSON")
    parser.add_argument("--output", required=True, help="Evaluation record JSON output")
    args = parser.parse_args()
    try:
        bundle = json.loads(Path(args.input).read_text(encoding="utf-8"))
        result = evaluate_benchmark_bundle(bundle)
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"ASDI_BENCHMARK_EVIDENCE_ERROR={exc}", file=sys.stderr)
        return 2
    print(f"ASDI_BENCHMARK_EVALUATION={result['status']}")
    print(f"EVIDENCE_TRUST={result['evidence_provenance']['trust_status']}")
    print(f"RECORD_SHA256={result['record_sha256']}")
    print("EXECUTION_AUTHORITY=false")
    print("MERGE_AUTHORITY=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

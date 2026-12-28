"""Run identical offline RAG diagnostics against two immutable Git revisions.

The bundled corpus is synthetic. This runner is plumbing validation only and
never emits trusted/production capability evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_SHA = re.compile(r"^[0-9a-f]{40}$")
HARNESS = "scripts/evaluate_rag_retrieval.py"
DATASET = "tests/fixtures/rag_retrieval_eval.json"
METRICS = (
    "recall_at_k", "mrr_at_k", "precision_at_k", "exact_recall_at_k",
    "paraphrase_recall_at_k", "negative_false_positive_rate",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args], cwd=repo, check=True, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
    )
    return completed.stdout.strip()


def run_revision(repo: Path, revision: str, worktree: Path) -> dict[str, Any]:
    git(repo, "worktree", "add", "--detach", str(worktree), revision)
    harness = worktree / HARNESS
    dataset = worktree / DATASET
    if not harness.is_file() or not dataset.is_file():
        raise RuntimeError("benchmark_harness_or_dataset_missing")
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(worktree),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    results = []
    for _ in range(2):
        completed = subprocess.run(
            [sys.executable, "-m", "scripts.evaluate_rag_retrieval"],
            cwd=worktree, env=env, check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120,
        )
        payload = json.loads(completed.stdout)
        if payload.get("schema_version") != 2 or payload.get("query_count") != 60:
            raise RuntimeError("unexpected_benchmark_output_schema")
        if "Synthetic offline fixture only" not in payload.get("note", ""):
            raise RuntimeError("benchmark_fixture_provenance_missing")
        results.append(payload)
    if results[0] != results[1]:
        raise RuntimeError("non_deterministic_repeated_trial")
    return {
        "revision": revision,
        "harness_sha256": sha256_file(harness),
        "dataset_sha256": sha256_file(dataset),
        "trial_count": len(results),
        "metrics": {key: results[0][key] for key in METRICS},
        "query_count": results[0]["query_count"],
        "document_count": results[0]["document_count"],
        "repeatability": "PASS",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--output", default="asdi-offline-benchmark-report.json")
    parser.add_argument("--source-run-id", required=True)
    args = parser.parse_args()
    if not _SHA.fullmatch(args.baseline) or not _SHA.fullmatch(args.candidate):
        parser.error("baseline and candidate must be full lowercase Git SHAs")
    if args.baseline == args.candidate:
        parser.error("baseline and candidate revisions must differ")
    if not args.source_run_id.isdigit():
        parser.error("source-run-id must be numeric")

    root = Path(__file__).resolve().parents[1]
    report: dict[str, Any]
    with tempfile.TemporaryDirectory(prefix="asdi-paired-benchmark-") as temp:
        temp_path = Path(temp)
        git(root, "fetch", "--no-tags", "origin", args.baseline, args.candidate)
        baseline = run_revision(root, args.baseline, temp_path / "baseline")
        candidate = run_revision(root, args.candidate, temp_path / "candidate")
        if baseline["harness_sha256"] != candidate["harness_sha256"]:
            raise SystemExit("benchmark_harness_changed_between_revisions")
        if baseline["dataset_sha256"] != candidate["dataset_sha256"]:
            raise SystemExit("benchmark_dataset_changed_between_revisions")
        report = {
            "schema_version": 1,
            "benchmark_suite_id": "rag-retrieval-offline-synthetic-v2",
            "source": "github-actions-hosted-cpu",
            "source_run_id": args.source_run_id,
            "baseline": baseline,
            "candidate": candidate,
            "metric_deltas_candidate_minus_baseline": {
                key: round(candidate["metrics"][key] - baseline["metrics"][key], 6)
                for key in METRICS
            },
            "provenance": {
                "production_evidence": False,
                "synthetic_fixture": True,
                "evidence_eligible": False,
                "trust_status": "DIAGNOSTIC_ONLY_NOT_FOR_CAPABILITY_PROMOTION",
                "model_inference_performed": False,
                "paid_services_used": False,
            },
            "authority": {
                "execution_authorized": False,
                "patch_authorized": False,
                "dispatch_authorized": False,
                "merge_authorized": False,
                "deploy_authorized": False,
            },
        }
        output = Path(args.output).resolve()
        output.write_text(
            json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"ASDI_OFFLINE_BENCHMARK=PASS")
        print(f"DATASET_SHA256={baseline['dataset_sha256']}")
        print(f"REPORT={output}")
        print("EVIDENCE_ELIGIBLE=false")
    git(root, "worktree", "prune")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Durable, bounded persistence for worker examples verified by independent REA."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from rag_store import RagStore
from scripts.rea_rag import record_successful_worker_example

MAX_RECORDS = 12
MAX_PATCH = 12000
_SECRET_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s]+"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"(?i)\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)\bsk-[A-Za-z0-9_-]{20,}\b"),
)


def _safe_text(value: object, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"invalid {field}")
    if any(ord(char) < 32 and char not in "\n\r\t" for char in value):
        raise ValueError(f"invalid {field}")
    return value.strip()


def _sanitize_patch(value: str) -> str:
    patch = _safe_text(value, "patch", MAX_PATCH)
    for pattern in _SECRET_PATTERNS:
        patch = pattern.sub(r"\1[REDACTED]", patch)
    if re.search(r"(?i)(private[_ -]?key|password\s*[:=])", patch):
        raise ValueError("patch contains sensitive material")
    return patch


def validate_records(records: object) -> list[dict]:
    if not isinstance(records, list) or len(records) > MAX_RECORDS:
        raise ValueError("invalid successful example collection")
    clean = []
    seen = set()
    for raw in records:
        if not isinstance(raw, dict):
            raise ValueError("invalid successful example")
        task_id = raw.get("task_id")
        evidence = raw.get("evidence_sha256")
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", task_id):
            raise ValueError("invalid task id")
        if not isinstance(evidence, str) or not re.fullmatch(r"[0-9a-f]{64}", evidence):
            raise ValueError("invalid evidence sha")
        instruction = _safe_text(raw.get("instruction"), "instruction", 4000)
        patch = _sanitize_patch(raw.get("patch_output"))
        key = (task_id, evidence)
        if key in seen:
            continue
        seen.add(key)
        clean.append({"task_id": task_id, "evidence_sha256": evidence,
                      "instruction": instruction, "patch_output": patch})
    return clean[-MAX_RECORDS:]


def import_state(state_path: Path, db_path: Path, namespace: str) -> int:
    state = json.loads(state_path.read_text(encoding="utf-8"))
    records = validate_records(state.get("rea_success_examples", []))
    for record in records:
        record_successful_worker_example(
            db_path, namespace=namespace, task_id=record["task_id"],
            instruction=record["instruction"], patch_output=record["patch_output"],
            evidence_sha256=record["evidence_sha256"],
        )
    return len(records)


def export_state(db_path: Path, output_path: Path, namespace: str) -> int:
    store = RagStore(db_path)
    rows = store.search(namespace=namespace, query="successful_worker_example", limit=20)
    records = []
    for row in rows:
        meta = row.get("metadata", {})
        content = row.get("content", "")
        if row.get("source") != "rea_success_example" or meta.get("status") != "PASS":
            continue
        try:
            instruction, patch = content.split("instruction:\n", 1)[1].split("\npatch_output:\n", 1)
            records.append({"task_id": meta["task_id"], "evidence_sha256": meta["evidence_sha256"],
                            "instruction": instruction, "patch_output": patch})
        except (KeyError, IndexError, ValueError):
            continue
    clean = validate_records(records[:MAX_RECORDS])
    output_path.write_text(json.dumps({"schema_version": 1, "records": clean},
                                      ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    return len(clean)


def record_verified(db_path: Path, namespace: str, catalog_path: Path, results_path: Path,
                    verification_path: Path, patch_path: Path) -> bool:
    verification = json.loads(verification_path.read_text(encoding="utf-8"))
    if (not isinstance(verification, dict)
            or verification.get("status") != "VERIFIED_PENDING_REVIEW"
            or verification.get("reason_code") != "exact_sha_verification_passed_review_required"
            or verification.get("execution_authorized") is not False
            or verification.get("patch_authorized") is not False):
        return False
    candidate_sha = verification.get("candidate_sha")
    if not isinstance(candidate_sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", candidate_sha):
        return False
    rows = [json.loads(line) for line in results_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    successful = [row for row in rows if isinstance(row, dict) and row.get("status") == "PASS"
                  and isinstance(row.get("task_id"), str)]
    if len(successful) != 1:
        return False
    task_id = successful[0]["task_id"]
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    tasks = catalog.get("tasks") if isinstance(catalog, dict) else None
    if not isinstance(tasks, list):
        return False
    matches = [task for task in tasks if isinstance(task, dict) and task.get("id") == task_id]
    if len(matches) != 1:
        return False
    try:
        instruction = _safe_text(matches[0].get("instruction"), "instruction", 4000)
        raw_patch = patch_path.read_text(encoding="utf-8")
        if not raw_patch.strip():
            return False
        patch = _sanitize_patch(raw_patch)
    except ValueError:
        return False
    evidence_sha = hashlib.sha256((candidate_sha + "\n" + patch).encode("utf-8")).hexdigest()
    record_successful_worker_example(
        db_path, namespace=namespace, task_id=task_id, instruction=instruction,
        patch_output=patch, evidence_sha256=evidence_sha,
    )
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("import", "export", "record-verified"), required=True)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--namespace", default="distributed-loop")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--results", type=Path)
    parser.add_argument("--verification", type=Path)
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    if args.mode == "import":
        if args.state is None:
            parser.error("--state required")
        count = import_state(args.state, args.db, args.namespace)
    elif args.mode == "export":
        if args.output is None:
            parser.error("--output required")
        count = export_state(args.db, args.output, args.namespace)
    else:
        required = (args.catalog, args.results, args.verification, args.patch)
        if any(value is None for value in required):
            parser.error("--catalog, --results, --verification and --patch required")
        count = int(record_verified(args.db, args.namespace, args.catalog, args.results,
                                    args.verification, args.patch))
    print(f"REA successful examples {args.mode}: {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

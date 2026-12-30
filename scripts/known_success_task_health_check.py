"""Read-only preflight for the pinned successful Obsidian boundary task."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

KNOWN_TASK_ID = "obsidian-search-notes-invalid-utf8-boundary-20261230-r2"
KNOWN_TEST_NAME = "test_search_notes_skips_invalid_utf8_boundary"


def validate_known_success_task(catalog_path: Path, test_path: Path) -> str:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    tasks = catalog.get("tasks") if isinstance(catalog, dict) else None
    if not isinstance(tasks, list):
        raise ValueError("task catalog is invalid")
    matches = [item for item in tasks if isinstance(item, dict) and item.get("id") == KNOWN_TASK_ID]
    if len(matches) != 1:
        raise ValueError("pinned known-success task is missing or ambiguous")
    task = matches[0]
    if task.get("allowed_paths") != ["tests/test_obsidian.py"]:
        raise ValueError("known-success task path boundary changed")
    instruction = task.get("instruction")
    if not isinstance(instruction, str) or not all(
        marker in instruction for marker in ("search_notes", "invalid UTF-8", "z-valid.md")
    ):
        raise ValueError("known-success task contract changed")
    tree = ast.parse(test_path.read_text(encoding="utf-8"))
    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    matches = [node for node in functions if node.name == KNOWN_TEST_NAME]
    if len(matches) != 1:
        raise ValueError("pinned regression test is missing or ambiguous")
    source = ast.get_source_segment(test_path.read_text(encoding="utf-8"), matches[0]) or ""
    if not all(marker in source for marker in ("write_bytes", "write_text", "search_notes", "z-valid.md")):
        raise ValueError("pinned regression test no longer covers the known-success contract")
    return f"tests/test_obsidian.py::{KNOWN_TEST_NAME}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--test-file", type=Path, required=True)
    args = parser.parse_args()
    node_id = validate_known_success_task(args.catalog, args.test_file)
    print(f"KNOWN_SUCCESS_TASK={KNOWN_TASK_ID}")
    print(f"READ_ONLY_TEST_NODE={node_id}")
    print("EXECUTION_DISPATCH_PATCH_HOLD_GATE=UNCHANGED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

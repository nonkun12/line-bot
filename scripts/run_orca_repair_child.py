"""Protected workflow entry point for one signed ORCA repair child."""
from __future__ import annotations

import base64
import binascii
import json
import os
import re
import subprocess
from pathlib import Path


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit("required_protected_environment_value_missing:" + name)
    return value


def main() -> int:
    authorization = json.loads(_required_env("ORCA_REPAIR_CHILD_AUTHORIZATION_JSON"))
    public_keys = json.loads(_required_env("ORCA_REPAIR_CHILD_PUBLIC_KEYS_JSON"))
    token = _required_env("ORCA_MULTI_LEASE_GITHUB_TOKEN")
    encoded_patch = _required_env("ORCA_REPAIR_CHILD_PATCH_BASE64")
    try:
        patch = base64.b64decode(encoded_patch, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeError):
        raise SystemExit("repair_child_patch_secret_invalid") from None
    if not isinstance(authorization, dict) or not isinstance(public_keys, dict):
        raise SystemExit("repair_child_authorization_or_keys_invalid")

    requested = os.environ.get("INPUT_BASE_SHA", "")
    if (not re.fullmatch(r"[0-9a-f]{40}", requested)
            or requested != authorization.get("base_sha")):
        raise SystemExit("repair_child_checkout_sha_mismatch")
    source_root = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "orca-repair-source"
    if source_root.exists():
        raise SystemExit("repair_child_source_worktree_already_exists")
    subprocess.run(
        ["git", "fetch", "--no-tags", "origin", requested],
        check=True, text=True, capture_output=True, timeout=60,
    )
    subprocess.run(
        ["git", "worktree", "add", "--detach", str(source_root), requested],
        check=True, text=True, capture_output=True, timeout=60,
    )
    head = subprocess.run(
        ["git", "-C", str(source_root), "rev-parse", "HEAD"], check=True,
        text=True, capture_output=True, timeout=10,
    ).stdout.strip()
    if head != requested:
        raise SystemExit("repair_child_source_worktree_sha_mismatch")

    repository = os.environ.get("GITHUB_REPOSITORY", "")
    if repository != "nonkun12/line-bot":
        raise SystemExit("repair_child_repository_mismatch")
    expected = {
        key: authorization[key] for key in (
            "parent_task_id", "child_task_id", "base_sha", "allowed_paths",
            "instruction_sha256", "repair_patch_sha256", "source_evidence_sha256",
            "recovery_evidence_sha256", "queue_ref_sha", "queue_revision",
        )
    }
    from scripts.orca_github_multi_lease_store import GitHubMultiLeaseStateStore
    from scripts.orca_repair_child_executor import execute_repair_child

    store = GitHubMultiLeaseStateStore(
        token=token, repository=repository, branch="orca-state",
        path="state/multi-lease-queue.json",
    )
    result = execute_repair_child(
        store=store, authorization=authorization, expected=expected,
        public_keys=public_keys, repo_root=source_root, patch_text=patch,
        test_path=authorization["allowed_paths"][0], timeout_seconds=180,
    )
    output = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "orca-repair-child-result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                      encoding="utf-8")
    print("REPAIR_CHILD_RESULT=" + result["status"])
    print("REPAIR_CHILD_RECEIPT_SHA256=" + result["durable_receipt"]["result_sha256"])
    print("REPAIR_CHILD_RECEIPT_COMMIT=" + result["receipt_commit_sha"])
    return 0 if result["status"] == "SUCCEEDED" else 1


if __name__ == "__main__":
    raise SystemExit(main())

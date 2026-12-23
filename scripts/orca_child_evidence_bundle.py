"""Create a deterministic, child-run-bound evidence archive for Sigstore attestation."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import tarfile
from pathlib import Path
from typing import Any


class ChildEvidenceBundleError(ValueError):
    """The child evidence cannot be bound to one exact Actions run."""


_REQUIRED = (
    "orca-child-worker-results.json",
    "orca-multi-lease-queue.json",
    "recovery-ai-state.json",
    "orca-budget-attestation.json",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_child_evidence_bundle(
    *, evidence_dir: Path, output_path: Path, env: dict[str, str] | None = None,
) -> dict[str, Any]:
    values = dict(os.environ if env is None else env)
    repository = values.get("GITHUB_REPOSITORY", "")
    repository_id = values.get("GITHUB_REPOSITORY_ID", "")
    run_id = values.get("GITHUB_RUN_ID", "")
    attempt = values.get("GITHUB_RUN_ATTEMPT", "")
    sha = values.get("GITHUB_SHA", "")
    workflow_ref = values.get("GITHUB_WORKFLOW_REF", "")
    event = values.get("GITHUB_EVENT_NAME", "")
    ref = values.get("GITHUB_REF", "")
    parent_id = values.get("ORCA_PARENT_RUN_ID", "")
    nonce = values.get("ORCA_CORRELATION_ID", "")
    slot = values.get("ORCA_WORKER_SLOT", "")
    if (repository != "nonkun12/line-bot"
            or not re.fullmatch(r"[1-9][0-9]{0,19}", repository_id)
            or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)
            or not re.fullmatch(r"[1-9][0-9]{0,5}", attempt)
            or not re.fullmatch(r"[0-9a-f]{40}", sha)
            or workflow_ref != f"{repository}/.github/workflows/orca-independent-worker.yml@refs/heads/main"
            or event != "workflow_dispatch" or ref != "refs/heads/main"
            or not re.fullmatch(r"[1-9][0-9]{0,19}", parent_id)
            or not re.fullmatch(r"[0-9a-f]{32}", nonce)
            or slot not in {"1", "2", "3"}):
        raise ChildEvidenceBundleError("child_evidence_run_identity_invalid")

    files: dict[str, Path] = {}
    for name in _REQUIRED:
        path = evidence_dir / name
        if not path.is_file() or path.stat().st_size > 20_000_000:
            raise ChildEvidenceBundleError("child_evidence_required_file_missing_or_oversize")
        files[name] = path
    optional_failure = evidence_dir / "minimal-autonomous-loop.jsonl"
    if optional_failure.exists():
        if not optional_failure.is_file() or optional_failure.stat().st_size > 5_000_000:
            raise ChildEvidenceBundleError("child_evidence_failure_file_invalid")
        files[optional_failure.name] = optional_failure

    manifest = {
        "schema_version": 1,
        "repository": repository,
        "repository_id": int(repository_id),
        "child_run_id": int(run_id),
        "child_run_attempt": int(attempt),
        "workflow_path": ".github/workflows/orca-independent-worker.yml",
        "workflow_ref": workflow_ref,
        "event": event,
        "ref": ref,
        "head_sha": sha,
        "parent_run_id": int(parent_id),
        "correlation_id": nonce,
        "slot": slot,
        "subjects": {name: _sha(path) for name, path in sorted(files.items())},
    }
    manifest_bytes = (json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ) + "\n").encode("utf-8")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0, compresslevel=9) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                entries = {**files, "manifest.json": None}
                for name in sorted(entries):
                    data = manifest_bytes if name == "manifest.json" else entries[name].read_bytes()
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o600
                    info.uid = info.gid = 0
                    info.uname = info.gname = ""
                    info.mtime = 0
                    import io
                    archive.addfile(info, io.BytesIO(data))
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, default=Path("/tmp"))
    parser.add_argument("--output", type=Path, default=Path("/tmp/orca-child-evidence.tar.gz"))
    args = parser.parse_args()
    manifest = build_child_evidence_bundle(
        evidence_dir=args.evidence_dir, output_path=args.output,
    )
    print("ORCA_CHILD_EVIDENCE_BUNDLE=" + hashlib.sha256(args.output.read_bytes()).hexdigest())
    print("ORCA_CHILD_EVIDENCE_RUN_ID=" + str(manifest["child_run_id"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

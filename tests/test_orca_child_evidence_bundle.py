from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile

import pytest

from scripts.orca_child_evidence_bundle import (
    ChildEvidenceBundleError, build_child_evidence_bundle,
)
from scripts.orca_budget_attestation import build_attestation


def _env():
    return {
        "GITHUB_REPOSITORY": "nonkun12/line-bot",
        "GITHUB_REPOSITORY_ID": "1287811740",
        "GITHUB_RUN_ID": "7001",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_WORKFLOW_REF": "nonkun12/line-bot/.github/workflows/orca-independent-worker.yml@refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "ORCA_PARENT_RUN_ID": "6001",
        "ORCA_CORRELATION_ID": "b" * 32,
        "ORCA_WORKER_SLOT": "2",
    }


def _files(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "orca-child-worker-results.json").write_text('{"claimed":1}\n')
    (root / "orca-multi-lease-queue.json").write_text('{"results":[]}\n')
    (root / "recovery-ai-state.json").write_text('{"schema_version":1,"tasks":{},"checkpoint":null}\n')
    env = _env()
    budget = build_attestation(
        repository=env["GITHUB_REPOSITORY"], repository_private=False,
        runner_label="ubuntu-24.04", owner_confirmed="true",
        run_id=env["GITHUB_RUN_ID"], run_attempt=env["GITHUB_RUN_ATTEMPT"],
        base_sha=env["GITHUB_SHA"], provider="litert-lm", model="gemma4-e2b",
        endpoint="http://127.0.0.1:9379/v1", inference_verified="true",
    )
    (root / "orca-budget-attestation.json").write_text(json.dumps(budget) + "\\n")
    return root


def test_bundle_binds_actual_child_run_and_all_subject_digests(tmp_path):
    evidence = _files(tmp_path / "evidence")
    out = tmp_path / "child.tar.gz"
    manifest = build_child_evidence_bundle(
        evidence_dir=evidence, output_path=out, env=_env(),
    )
    assert manifest["child_run_id"] == 7001
    assert manifest["parent_run_id"] == 6001
    assert manifest["slot"] == "2"
    assert set(manifest["subjects"]) == {
        "orca-child-worker-results.json", "orca-multi-lease-queue.json",
        "recovery-ai-state.json", "orca-budget-attestation.json",
    }
    with tarfile.open(out, "r:gz") as archive:
        embedded = json.load(archive.extractfile("manifest.json"))
        assert embedded == manifest
        for name, digest in manifest["subjects"].items():
            assert hashlib.sha256(archive.extractfile(name).read()).hexdigest() == digest


def test_bundle_is_deterministic_for_same_inputs(tmp_path):
    evidence = _files(tmp_path / "evidence")
    env = _env()
    first, second = tmp_path / "one.tar.gz", tmp_path / "two.tar.gz"
    build_child_evidence_bundle(evidence_dir=evidence, output_path=first, env=env)
    build_child_evidence_bundle(evidence_dir=evidence, output_path=second, env=env)
    assert first.read_bytes() == second.read_bytes()


@pytest.mark.parametrize("key,value", [
    ("GITHUB_RUN_ID", "7001:2"),
    ("GITHUB_RUN_ATTEMPT", "0"),
    ("GITHUB_SHA", "bad"),
    ("GITHUB_WORKFLOW_REF", "fork/repo/workflow.yml@refs/heads/main"),
    ("GITHUB_EVENT_NAME", "push"),
    ("GITHUB_REF", "refs/heads/feature"),
    ("ORCA_PARENT_RUN_ID", "7001:1"),
    ("ORCA_CORRELATION_ID", "not-a-nonce"),
    ("ORCA_WORKER_SLOT", "4"),
])
def test_bundle_rejects_wrong_run_provenance(tmp_path, key, value):
    evidence = _files(tmp_path / "evidence")
    env = _env()
    env[key] = value
    with pytest.raises(ChildEvidenceBundleError, match="run_identity_invalid"):
        build_child_evidence_bundle(
            evidence_dir=evidence, output_path=tmp_path / "child.tar.gz", env=env,
        )


def test_bundle_requires_all_canonical_evidence_files(tmp_path):
    evidence = _files(tmp_path / "evidence")
    (evidence / "recovery-ai-state.json").unlink()
    with pytest.raises(ChildEvidenceBundleError, match="required_file_missing"):
        build_child_evidence_bundle(
            evidence_dir=evidence, output_path=tmp_path / "child.tar.gz", env=_env(),
        )

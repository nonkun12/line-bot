"""Fail-closed admission checks for externally sourced ASDI benchmark datasets.

This validates declarations and content identity only. It does not download,
inspect, license-clear, de-identify, attest, or promote a dataset.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse


class BenchmarkDatasetError(ValueError):
    """Raised when a benchmark dataset manifest is incomplete or unsafe."""


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _required_text(value: object, field: str, limit: int = 500) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise BenchmarkDatasetError(f"{field}_invalid")
    return value.strip()


def validate_dataset_manifest(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a non-synthetic dataset manifest without granting trusted status."""
    if not isinstance(manifest, Mapping):
        raise BenchmarkDatasetError("manifest_invalid")
    if manifest.get("schema_version") != 1:
        raise BenchmarkDatasetError("schema_version_unsupported")
    if manifest.get("synthetic_fixture") is not False:
        raise BenchmarkDatasetError("synthetic_dataset_rejected")
    if manifest.get("license_review_passed") is not True:
        raise BenchmarkDatasetError("license_review_required")
    if manifest.get("privacy_review_passed") is not True:
        raise BenchmarkDatasetError("privacy_review_required")
    if manifest.get("human_dataset_approval") is not True:
        raise BenchmarkDatasetError("human_dataset_approval_required")

    suite_id = _required_text(manifest.get("benchmark_suite_id"), "benchmark_suite_id")
    version = _required_text(manifest.get("dataset_version"), "dataset_version", 100)
    digest = _required_text(manifest.get("dataset_sha256"), "dataset_sha256", 64)
    if not _SHA256.fullmatch(digest):
        raise BenchmarkDatasetError("dataset_sha256_invalid")

    source = manifest.get("source")
    if not isinstance(source, Mapping):
        raise BenchmarkDatasetError("source_missing")
    source_name = _required_text(source.get("name"), "source_name")
    source_url = _required_text(source.get("url"), "source_url")
    license_id = _required_text(source.get("license_id"), "license_id", 200)
    license_url = _required_text(source.get("license_url"), "license_url")
    for field, value in (("source_url", source_url), ("license_url", license_url)):
        parsed = urlparse(value)
        if parsed.scheme != "https" or not parsed.netloc:
            raise BenchmarkDatasetError(f"{field}_must_be_https")

    count = manifest.get("record_count")
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise BenchmarkDatasetError("record_count_invalid")
    families = manifest.get("task_families")
    if (not isinstance(families, list) or not families
            or any(not isinstance(x, str) or not x.strip() or len(x) > 100 for x in families)
            or len(set(families)) != len(families)):
        raise BenchmarkDatasetError("task_families_invalid")

    result = {
        "schema_version": 1,
        "benchmark_suite_id": suite_id,
        "dataset_version": version,
        "dataset_sha256": digest,
        "record_count": count,
        "task_families": sorted(families),
        "source": {
            "name": source_name,
            "url": source_url,
            "license_id": license_id,
            "license_url": license_url,
        },
        "synthetic_fixture": False,
        "license_review_passed": True,
        "privacy_review_passed": True,
        "human_dataset_approval": True,
        "trust_status": "UNTRUSTED_PENDING_INDEPENDENT_ATTESTATION",
        "capability_evidence_eligible": False,
    }
    canonical = json.dumps(result, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False).encode("utf-8")
    result["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
    return result

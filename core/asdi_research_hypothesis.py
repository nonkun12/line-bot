"""Fail-closed contract for evidence-backed ASDI research hypotheses.

This module validates plans only. It does not call models, run benchmarks,
write patches, dispatch workflows, or grant execution/merge/deploy authority.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any


_REQUIRED_TEXT = (
    "hypothesis_id",
    "title",
    "problem_statement",
    "mechanism",
    "expected_effect",
    "falsification_criterion",
    "evidence_basis",
)
_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{2,95}$")


class HypothesisValidationError(ValueError):
    """Raised when a research hypothesis is incomplete or unsafe."""


def validate_research_hypothesis(payload: Any) -> dict[str, Any]:
    """Validate and canonically fingerprint a bounded research plan."""
    if not isinstance(payload, dict):
        raise HypothesisValidationError("hypothesis_must_be_object")

    for key in _REQUIRED_TEXT:
        value = payload.get(key)
        if not isinstance(value, str) or not value.strip():
            raise HypothesisValidationError(f"{key}_required")
    if not _ID.fullmatch(payload["hypothesis_id"]):
        raise HypothesisValidationError("hypothesis_id_invalid")

    targets = payload.get("target_benchmark_ids")
    protected = payload.get("protected_benchmark_ids")
    if not isinstance(targets, list) or not targets or not all(
        isinstance(x, str) and _ID.fullmatch(x) for x in targets
    ):
        raise HypothesisValidationError("target_benchmarks_invalid")
    if len(set(targets)) != len(targets):
        raise HypothesisValidationError("target_benchmarks_duplicate")
    if not isinstance(protected, list) or not all(
        isinstance(x, str) and _ID.fullmatch(x) for x in protected
    ):
        raise HypothesisValidationError("protected_benchmarks_invalid")
    if len(set(protected)) != len(protected) or set(targets) & set(protected):
        raise HypothesisValidationError("benchmark_sets_overlap_or_duplicate")

    threshold = payload.get("minimum_effect")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        raise HypothesisValidationError("minimum_effect_invalid")
    if not math.isfinite(threshold) or not 0 < threshold <= 1:
        raise HypothesisValidationError("minimum_effect_out_of_range")

    paths = payload.get("proposed_paths")
    if not isinstance(paths, list) or not paths:
        raise HypothesisValidationError("proposed_paths_required")
    for path in paths:
        if (
            not isinstance(path, str)
            or not path
            or path.startswith("/")
            or "\\" in path
            or any(part in ("", ".", "..") for part in path.split("/"))
            or not (path.startswith("core/") or path.startswith("tests/") or path.startswith("docs/"))
        ):
            raise HypothesisValidationError("proposed_paths_out_of_scope")
    if len(set(paths)) != len(paths):
        raise HypothesisValidationError("proposed_paths_duplicate")

    cost = payload.get("cost_ceiling_usd")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        raise HypothesisValidationError("cost_ceiling_invalid")
    if not math.isfinite(cost) or cost != 0:
        raise HypothesisValidationError("free_only_cost_ceiling_required")

    canonical = {
        "hypothesis_id": payload["hypothesis_id"],
        "title": payload["title"].strip(),
        "problem_statement": payload["problem_statement"].strip(),
        "mechanism": payload["mechanism"].strip(),
        "expected_effect": payload["expected_effect"].strip(),
        "falsification_criterion": payload["falsification_criterion"].strip(),
        "evidence_basis": payload["evidence_basis"].strip(),
        "target_benchmark_ids": sorted(targets),
        "protected_benchmark_ids": sorted(protected),
        "minimum_effect": float(threshold),
        "proposed_paths": sorted(paths),
        "cost_ceiling_usd": 0,
        "requires_human_approval": True,
        "authority": {
            "execute_code": False,
            "dispatch_allowed": False,
            "patch_allowed": False,
            "merge_allowed": False,
            "deploy_allowed": False,
        },
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {**canonical, "sha256": hashlib.sha256(encoded.encode("utf-8")).hexdigest()}

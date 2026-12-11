"""Verify OneComp ARC exact archival and recall without loading quantization dependencies.

Run in a dedicated environment after: pip install --no-deps -r scripts/requirements-onecomp-arc.txt
"""
from __future__ import annotations

import importlib.metadata
import tempfile
import sys
from pathlib import Path

from onecomp import CompactionConfig, CompactionRunner

EXPECTED_VERSION = "1.5.0"


def main() -> int:
    version = importlib.metadata.version("onecomp")
    if "torch" in sys.modules or "transformers" in sys.modules:
        raise SystemExit("quantization_stack_imported_during_arc_smoke")
    if version != EXPECTED_VERSION:
        raise SystemExit(f"unexpected_onecomp_version:{version}")

    original = "ARC exact-recall smoke test\n" + "日本語とUnicodeを含む長いログ行です。\n" * 500
    with tempfile.TemporaryDirectory(prefix="onecomp-arc-smoke-") as tmp:
        config = CompactionConfig.persistent(
            str(Path(tmp) / "archive"),
            keep_recent=2,
            max_recall_units=16_384,
        )
        with CompactionRunner(config) as compactor:
            record = compactor.record_observation(
                command="onecomp-arc-smoke",
                content=original,
                returncode=0,
                tags=["smoke", "exact-recall"],
            )
            response = compactor.handle_action(f"_recall §{record.obs_id}")
            if response is None or not response.exact:
                raise SystemExit("arc_recall_not_exact")
            if response.body != original:
                raise SystemExit("arc_recall_content_mismatch")

    print("ONECOMP_ARC_SMOKE=PASS")
    print(f"ONECOMP_VERSION={version}")
    print(f"ARCHIVED_CHARS={len(original)}")
    print("EXACT_RECALL=PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

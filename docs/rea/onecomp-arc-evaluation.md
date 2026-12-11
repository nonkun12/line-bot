# OneComp ARC 1.5.0 — isolated evaluation

This is an opt-in evaluation only. It does **not** install OneComp into the Loop runtime or change any production workflow, model provider, approval gate, REA gate, Recovery AI HOLD, deployment, or merge behavior.

## Why ARC first

ARC archives long agent/tool observations in SQLite and replaces them with addressable citations. Exact text can be recovered by observation ID, line range, or chunk. The ARC implementation uses the Python standard library; installing the normal `onecomp` dependency set would also install the quantization stack, so this evaluation uses a dedicated environment and `--no-deps`.

## Isolated setup

Use Python 3.12 or 3.13 in a disposable environment (the upstream install guide currently specifies Python 3.12 or later and below 3.14). The v1.5.0 GitHub release is tagged and signed, while the PyPI listing currently shows 1.4.1; therefore the dependency is pinned to the verified v1.5.0 source commit rather than requesting a not-yet-listed PyPI version:

```bash
python3.13 -m venv .venv-onecomp-arc
.venv-onecomp-arc/bin/python -m pip install --no-deps -r scripts/requirements-onecomp-arc.txt
.venv-onecomp-arc/bin/python scripts/onecomp_arc_smoke.py
.venv-onecomp-arc/bin/python scripts/onecomp_arc_loop_benchmark.py
.venv-onecomp-arc/bin/python scripts/onecomp_arc_actual_log_benchmark.py
.venv-onecomp-arc/bin/python scripts/onecomp_arc_ab_benchmark.py
.venv-onecomp-arc/bin/python scripts/onecomp_arc_cli_boundary.py
```

The smoke check records a multi-line Unicode payload in a temporary SQLite archive, recalls it, and requires exact Python string content. It also verifies the installed package version. The synthetic benchmark uses deterministic, credential-free Loop-shaped worker/pytest output. A separate real-log benchmark uses only a short sanitized diagnostic excerpt from failed Actions run `48733893219`; task IDs and fingerprints are redacted, and no raw logs or credentials are committed. It measures model-visible character reduction without imposing a synthetic 50% threshold on this short real sample, requires exact recall, and explicitly checks that the NO_CHANGE failure, Recovery AI HOLD, safety BLOCKED result, failed Loop outcome, and REA candidate ineligibility survive recall.

The same-input A/B benchmark alternates raw pass-through and ARC runs over identical deterministic observations, takes seven measurements, and reports median host-side preprocessing time. The ARC measurement includes archive writes, compaction, and exact recall; the baseline measures raw context preparation. It also reports model-visible character reduction and archive size. **It does not call an LLM**, so it cannot establish tokenization cost, inference savings, or end-to-end Loop speedup. A positive preprocessing overhead is expected; any claimed total speedup requires a separate controlled test with the same model, prompt, task, and provider, measuring inference plus archive/recall time.

The CLI boundary check runs harmless child processes: one successful verbose command must be archived and cited; a second command deliberately exceeds a tiny archive quota and must pass through its original interleaved stdout/stderr and exit status unchanged. Every archive is temporary and deleted on exit.

## Acceptance criteria before Loop integration

1. The isolated smoke check passes with OneComp exactly 1.5.0 and without importing PyTorch/Transformers.
2. The synthetic Loop-shaped benchmark demonstrates at least 50% model-visible character reduction with exact recall. The sanitized real-run benchmark reports its measured reduction without a pass threshold and requires exact recall plus preservation of all safety signals.
3. The A/B benchmark completes all seven rounds with exact recall, reports raw and ARC preprocessing medians, model-visible reduction, and archive size. Its output is explicitly not treated as evidence of end-to-end speedup.
4. The standalone CLI boundary preserves exact output ordering and child exit status on archive failure, and commits exactly one observation on successful archiving.
5. A later integration-level test must prove archive/recall failure cannot change Loop task status, approval, allowed paths, REA, Recovery AI HOLD, or candidate eligibility.
6. Archive storage is scoped per run/session, has an explicit retention/size policy, and contains no secrets or unredacted credentials.
7. Only after independent review and evidence should an opt-in adapter be proposed. The existing worker and Loop workflows remain unchanged until then.

## Integration boundary

Upstream ARC documents `CompactionRunner` for host-owned agent histories and `onecomp-arc run -- <argv...>` for standalone command output. The current Loop worker is a Python subprocess-based runner, not Claude Code, Codex, or OpenHands. This PR deliberately does not install host hooks, wrap production pytest calls, alter transcript construction, or add a runtime dependency. The next step is measuring whether token/inference savings outweigh archive and recall overhead with a same-task, same-model controlled run. Any later adapter must preserve existing exit codes and worker output contracts and remain fail-open.

Upstream documentation: https://fujitsuresearch.github.io/OneCompression/user-guide/arc-compaction/

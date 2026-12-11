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
.venv-onecomp-arc/bin/python scripts/onecomp_arc_cli_boundary.py
.venv-onecomp-arc/bin/python scripts/onecomp_arc_integration_boundary.py
```

The smoke check records a multi-line Unicode payload in a temporary SQLite archive, recalls it, and requires exact Python string content. It also verifies the installed package version. The synthetic benchmark uses deterministic, credential-free Loop-shaped worker/pytest output. A separate real-log benchmark uses only a short sanitized diagnostic excerpt from failed Actions run `48733893219`; task IDs and fingerprints are redacted, and no raw logs or credentials are committed. It measures model-visible character reduction without imposing a synthetic 50% threshold on this short real sample, requires exact recall, and explicitly checks that the NO_CHANGE failure, Recovery AI HOLD, safety BLOCKED result, failed Loop outcome, and REA candidate ineligibility survive recall. The CLI boundary check runs harmless child processes: one successful verbose command must be archived and cited; a second command deliberately exceeds a tiny archive quota and must pass through its original interleaved stdout/stderr and exit status unchanged. Every archive is temporary and deleted on exit.

## Integration boundary contract harness

`scripts/onecomp_arc_integration_boundary.py` exercises the actual ARC 1.5.0 archive/recall API through a deliberately narrow adapter that receives only the compactor and context text. It has no reference to Loop task state, execution approval, allowed paths, REA status, Recovery AI HOLD, or candidate eligibility. The harness verifies exact recall on success, original-context fallback on simulated archive-write and recall-read failures, and an unchanged immutable safety-state snapshot across all cases.

**Scope limitation:** this is an isolated adapter-contract test, not proof of production Loop integration. It cannot establish that an unimplemented production adapter preserves real worker state. Production integration remains disabled; this harness must not be represented as a live Loop safety gate.

## Acceptance criteria before Loop integration

1. The isolated smoke check passes with OneComp exactly 1.5.0 and without importing PyTorch/Transformers.
2. The synthetic Loop-shaped benchmark demonstrates at least 50% model-visible character reduction with exact recall. The sanitized real-run benchmark reports its measured reduction without a pass threshold and requires exact recall plus preservation of all safety signals.
3. The standalone CLI boundary preserves exact output ordering and child exit status on archive failure, and commits exactly one observation on successful archiving.
4. The isolated adapter contract test passes exact recall, fail-open archive/recall behavior, and unchanged safety-state snapshot assertions. A separate production-level integration review and tests remain mandatory before enabling any adapter.
5. Archive storage is scoped per run/session, has an explicit retention/size policy, and contains no secrets or unredacted credentials.
6. Only after independent review and evidence should an opt-in adapter be proposed. The existing worker and Loop workflows remain unchanged until then.

## Integration boundary

Upstream ARC documents `CompactionRunner` for host-owned agent histories and `onecomp-arc run -- <argv...>` for standalone command output. The current Loop worker is a Python subprocess-based runner, not Claude Code, Codex, or OpenHands. This evaluation does not install host hooks, wrap production pytest calls, alter transcript construction, or add a runtime dependency. Any later adapter must preserve existing exit codes and worker output contracts and remain fail-open. Approval, allowed-path, REA, Recovery AI HOLD, and candidate eligibility must remain owned by the existing Loop safety system and inaccessible to the ARC adapter.

Upstream documentation: https://fujitsuresearch.github.io/OneCompression/user-guide/arc-compaction/

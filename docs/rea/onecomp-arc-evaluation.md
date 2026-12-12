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
.venv-onecomp-arc/bin/python scripts/onecomp_arc_lfm3_ab_benchmark.py
.venv-onecomp-arc/bin/python scripts/onecomp_arc_cli_boundary.py
```

The smoke check records a multi-line Unicode payload in a temporary SQLite archive, recalls it, and requires exact Python string content. It also verifies the installed package version. The synthetic benchmark uses deterministic, credential-free Loop-shaped worker/pytest output. A separate real-log benchmark uses only a short sanitized diagnostic excerpt from failed Actions run `48733893219`; task IDs and fingerprints are redacted, and no raw logs or credentials are committed. It measures model-visible character reduction without imposing a synthetic 50% threshold on this short real sample, requires exact recall, and explicitly checks that the NO_CHANGE failure, Recovery AI HOLD, safety BLOCKED result, failed Loop outcome, and REA candidate ineligibility survive recall.

The same-input preprocessing A/B benchmark alternates raw pass-through and ARC runs over identical deterministic observations, takes seven measurements, and reports median host-side preparation time. The ARC measurement includes archive writes, compaction, and exact recall; the baseline measures raw context preparation. It also reports model-visible character reduction and archive size. A separate local-model A/B benchmark starts Ollama on the GitHub-hosted runner, pulls the existing free LFM3 model tag, warms it, and compares one raw/ARC pair as a bounded smoke measurement (not a statistically robust benchmark). It reports actual Ollama prompt token counts, prompt-evaluation time, and total request time. No paid provider or production Loop state is used. The synthetic model benchmark is not a production workload; its reduced fixture uses two observations with 24 diagnostic lines each and an 8,192-token context to keep CI runtime bounded. An additional end-to-end A/B benchmark reconstructs five distinct sanitized three-observation task packets from allowlisted fields in five real Loop Actions artifacts (test target file, target symbol, and diagnostic class only). The fixture contains only a strict allowlist of target_file, target_symbol, and diagnostic_class; no task instruction, policy, task result, approval, REA, HOLD, queue, credential, or raw-log data is supplied to ARC or the model. It compares five alternating raw/ARC pairs per packet (25 pairs total) against the same local LFM3 model and includes ARC archive/compact/exact-recall time in the ARC end-to-end measurement. Task/run IDs, nonces, fingerprints, commit hashes, credentials, and raw logs are omitted. These are artifact-derived diagnostic metadata packets, not full model transcripts or a statistically representative sample of all Loop workloads; the measured benefit remains workload-dependent and does not authorize production integration.

The CLI boundary check runs harmless child processes: one successful verbose command must be archived and cited; a second command deliberately exceeds a tiny archive quota and must pass through its original interleaved stdout/stderr and exit status unchanged. Every archive is temporary and deleted on exit.

## Acceptance criteria before Loop integration

1. The isolated smoke check passes with OneComp exactly 1.5.0 and without importing PyTorch/Transformers.
2. The synthetic Loop-shaped benchmark demonstrates at least 50% model-visible character reduction with exact recall. The sanitized real-run benchmark reports its measured reduction without a pass threshold and requires exact recall plus preservation of all safety signals.
3. The preprocessing A/B benchmark completes all seven rounds with exact recall, reports raw and ARC preprocessing medians, model-visible reduction, and archive size. The reduced Ollama/LFM3 smoke benchmark completes five alternating raw/ARC pairs, reports median actual prompt tokens and model evaluation/total times, and confirms exact recall before inference; results remain specific to the synthetic fixture and are not a production workload.
4. The standalone CLI boundary preserves exact output ordering and child exit status on archive failure, and commits exactly one observation on successful archiving.
5. The multi-task real-run A/B benchmark must process at least five distinct allowlisted diagnostic packets, complete five alternating raw/ARC pairs per packet, warm both full raw and ARC request shapes before timing, make each RAW round unique to avoid warm-prefix cache bias, verify exact recall for every observation, and report per-packet plus aggregate token, prompt-evaluation, model-only, archive/compact/recall, and end-to-end medians. It must reject any field outside the explicit allowlist and prove sensitive operational-state markers are absent before benchmark inference. This establishes a five-packet workload sample only, not universal performance or production readiness. A later integration-level test must prove archive/recall failure cannot change Loop task status, approval, allowed paths, REA, Recovery AI HOLD, or candidate eligibility.
6. Archive storage is scoped per run/session, has an explicit retention/size policy, and contains no secrets or unredacted credentials.
7. Only after independent review and evidence should an opt-in adapter be proposed. The existing worker and Loop workflows remain unchanged until then.

## Integration boundary

Upstream ARC documents `CompactionRunner` for host-owned agent histories and `onecomp-arc run -- <argv...>` for standalone command output. The current Loop worker is a Python subprocess-based runner, not Claude Code, Codex, or OpenHands. This PR deliberately does not install host hooks, wrap production pytest calls, alter transcript construction, or add a runtime dependency. The five-packet artifact-derived LFM3 A/B is included as a separate isolated benchmark. Results remain isolated from production; a later adapter still requires independent review and integration-boundary evidence. The production worker remains unchanged. Any later adapter must preserve existing exit codes and worker output contracts and remain fail-open.

Upstream documentation: https://fujitsuresearch.github.io/OneCompression/user-guide/arc-compaction/

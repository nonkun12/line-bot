# L1 / Quarantine daily operations

All commands below are local-only. Issue synchronization defaults to dry-run; this guide never enables --apply.

## Daily / fast feedback

| Scenario | Command | What to verify |
|---|---|---|
| One-command L1 + regression + TTL bundle | make gate-l1-bundle BASE_REF=HEAD~1 | Clean committed tree, L1 state receipt, quarantine pipeline tests, TTL report, Markdown and Issue plan |
| Fast main gate | make l1-main | not quarantine tests; nonzero pytest exit is preserved |
| Observe quarantined tests | make l1-quarantine-observe | Logs and JUnit under .loop_artifacts/quarantine/; failures do not affect the main gate |
| Quarantine pipeline regression | make test-quarantine-pipeline | JUnit and log under .loop_artifacts/unit/ |
| TTL + formatted report + Issue plan | make ttl-dryrun AS_OF=2026-12-24 | FAIL/WARN counts, summary Markdown, webhook JSON, plan JSON |

## Before promotion to L2 / PR

| Scenario | Command | What to verify |
|---|---|---|
| Deterministic order/repeat check | make l1-random | Two seeds and three repetitions; requires pytest-randomly and pytest-repeat |
| Restrict plan to new Issues and comments | make ttl-plan-dryrun ALLOW_ACTIONS=CREATE,COMMENT | No CLOSE_CANDIDATE entries |
| Explicitly inspect resolved candidates | make ttl-plan-dryrun REPO=owner/repo TOKEN_ENV=GITHUB_TOKEN ALLOW_ACTIONS=CREATE,COMMENT,CLOSE_CANDIDATE | Read-only Issue lookup; candidate comments only; no Issue close and no writes |
| Pin the branch point | make gate-l1-bundle BASE_REF=<exact-ancestor-sha> | Base is an ancestor of HEAD; working tree is clean |

The default ALLOW_ACTIONS is deliberately CREATE,COMMENT. Allowing CLOSE_CANDIDATE must be explicit. The synchronizer's default remains dry-run even when REPO and a read token are supplied.

## Inventory / cleanup

| Scenario | Command | What to verify |
|---|---|---|
| Inspect current TTL plan | cat .loop_artifacts/ttl/quarantine_issue_plan.json | automatic_close=false, expected allowlist, and existing_issue_lookup status |
| Inspect audit report | cat .loop_artifacts/ttl/quarantine_report.json | as_of, fail_count, warn_count, finding fingerprints |
| Remove generated artifacts | make clean-artifacts | Deletes .loop_artifacts/ and pytest temp caches; preserves .loop_state/ |

## Important behavior

- l1-pregate requires a clean, committed working tree and an exact base ref. It runs the environment drift check, the main pytest gate, and the quarantine observation internally.
- The fast pre-gate writes .loop_state/l1_state.json. It does not issue the promotion attestation unless the explicit stability mode is requested by another workflow.
- ttl-check is intentionally non-strict here: it always writes the report and returns success for findings, allowing formatting and plan generation to complete. TTL FAILs remain visible in the report and must be treated as a promotion blocker.
- l1-main and the pipeline test target use Bash pipefail, so tee cannot hide a failing pytest exit code.
- l1-random requires the optional pytest-randomly and pytest-repeat packages. Install them only in the development environment if this target is needed.
- No Make target applies Issue writes, merges a PR, dispatches production workers, or deploys.

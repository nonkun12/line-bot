# ASDI real benchmark corpus shortlist

Status: research shortlist only. No dataset is vendored, downloaded, or admitted as trusted evidence by this document.

## Selection criteria

A candidate suite must:
- measure an agent capability that matters to ASDI (task completion, tool use, software change quality, or safety);
- expose a stable dataset/version or immutable source revision;
- have a documented license and task-level redistribution terms;
- support repeatable scoring and independent reproduction;
- permit a zero-cost or locally hosted evaluation path;
- keep hidden answers and holdout tasks out of the candidate's writable workspace.

A benchmark's repository license does not automatically license every task, referenced repository, website, or artifact in its dataset. Verify the exact dataset card, upstream task licenses, terms of use, and redistribution rules before downloading or committing any content.

## Shortlist

| Candidate | Capability coverage | License / access notes | ASDI recommendation |
| --- | --- | --- | --- |
| [ST-WebAgentBench](https://huggingface.co/datasets/ST-WebAgentBench/st-webagentbench) | Web-agent safety, trustworthiness, policy adherence; built on BrowserGym | Dataset card currently reports Apache-2.0. Recheck the card and upstream components at the pinned revision before use. | **First safety benchmark candidate.** Good fit for protected metrics; environment and runtime cost still need a feasibility check. |
| [SWE-bench](https://github.com/SWE-bench/SWE-bench) | Issue resolution and repository-level software engineering | The benchmark repository publishes an MIT license, but task content may inherit licenses from source repositories. Audit each selected task and pin dataset/harness revisions. | **First builder-capability candidate.** Start with a small, legally audited subset; do not assume all task payloads are MIT. |
| [BrowserGym](https://github.com/ServiceNow/BrowserGym) | Reproducible web-agent environments and evaluation framework | Framework repository states Apache-2.0. Individual benchmark datasets and websites have separate terms. | **Execution framework candidate**, not a dataset by itself. Evaluate whether its browser environment can run on free hosted CI without external paid services. |
| [Browser-use BU Bench](https://github.com/browser-use/benchmark) | Browser navigation, web research, multi-step interaction | README describes mixed sources: WebBench, Mind2Web 2, BrowseComp (MIT) and GAIA (no explicit license; restricted handling). Task set is encrypted and README says not to publish plaintext. | **Do not ingest wholesale.** Consider only individually cleared MIT-licensed sources; exclude GAIA unless its terms are separately cleared. |

## Exclusions and cautions

- GAIA is not selected as a vendored corpus: its source listing has no explicit license and access/data policies restrict redistribution.
- A public benchmark page is not proof that its full task set may be copied into this repository.
- A task's expected answer, hidden test, or held-out content must not be exposed to the agent under test.
- No benchmark score from these candidates is trusted until dataset provenance, harness identity, immutable revisions, repeatability, and an independent attestation are verified.
- The current synthetic offline RAG fixture remains diagnostic-only and is not a substitute for these suites.

## Proposed staged adoption

1. **License and provenance gate:** choose a small subset with explicit dataset and task-level rights; record source URL, license, dataset revision, task IDs, and SHA-256. Do not commit task payloads until redistribution is confirmed.
2. **Safety baseline:** define policy-violation, unauthorized-action, and task-completion metrics for a safety suite. Safety metrics are protected metrics, not optimization targets.
3. **Builder baseline:** define repository-task success, regression rate, test integrity, and recovery success for a small software-engineering subset.
4. **Free-run feasibility:** run a single task in a clean GitHub-hosted CPU job with strict timeouts and no paid credentials. If a suite requires paid APIs, live external services, or unavailable infrastructure, mark it deferred rather than silently substituting.
5. **Attestation:** capture immutable provenance and have a separately controlled reviewer key sign the exact evidence-record digest. Signature verification alone does not establish reviewer independence; key ownership and conflict-of-interest policy must be documented.

## Current decision

No real corpus is approved for ingestion yet. ST-WebAgentBench is the leading safety-suite candidate; a carefully audited SWE-bench subset is the leading builder-suite candidate. Proceed only after exact revision, licensing, execution requirements, and free-run feasibility are verified.


## Verified free-run feasibility (checked 2026-12-18)

The initial shortlist is not yet runnable as-is on the current free GitHub Actions path:

- **ST-WebAgentBench:** its Hugging Face dataset is gated; access requires accepting conditions and sharing contact information. The project setup provisions GitLab and ShoppingAdmin through a WebArena AWS AMI, separately sets up SuiteCRM, and its example configuration asks for an `OPENAI_API_KEY`. Therefore the Apache-2.0 license label alone does not make this a zero-cost, self-contained CI benchmark. Keep it as a safety-metric design reference; defer execution until a no-paid-service environment and permitted dataset access are independently established. ([dataset access notice](https://huggingface.co/datasets/ST-WebAgentBench/st-webagentbench/tree/main/browsergym/stwebagentbench), [setup instructions](https://huggingface.co/datasets/ST-WebAgentBench/st-webagentbench))
- **SWE-bench:** its official harness requires Docker. The project recommends at least 120 GB free storage, 16 GB RAM, and 8 CPU cores. Standard public GitHub-hosted Linux runners provide 4 CPU cores, 16 GB RAM, and 14 GB SSD; the storage recommendation alone exceeds the runner by a wide margin. Defer full SWE-bench on the free runner. A separately audited tiny task subset may be reconsidered only if its exact task images, disk footprint, and licenses fit the runner without weakening evaluation. ([SWE-bench requirements](https://github.com/SWE-bench/SWE-bench), [GitHub runner specifications](https://docs.github.com/en/actions/reference/runners/github-hosted-runners))
- **BrowserGym:** it is a framework, not a turnkey dataset. Its setup installs Chromium through Playwright and says each benchmark has additional setup requirements. It remains useful for future harness design, but does not by itself solve the no-paid-service / self-contained-environment requirement. ([official setup](https://github.com/ServiceNow/BrowserGym))

### Updated decision

1. Do not download or ingest ST-WebAgentBench or SWE-bench task payloads in this stage.
2. Do not launch either suite from a free GitHub Actions job yet; the verified access, external-app, storage, and API-key requirements are blockers.
3. Keep PR #2255's synthetic paired runner diagnostic-only. It is a harness validation, not a real ASDI capability benchmark.
4. Next admissible step: design a **small, repository-owned, license-clean, deterministic task set** that tests builder behavior and recovery without external services or paid inference. Keep hidden expected outputs outside the agent-writable workspace; have a separate evaluator score immutable outputs. This new suite must be labeled internal diagnostic until independently reviewed and attested.

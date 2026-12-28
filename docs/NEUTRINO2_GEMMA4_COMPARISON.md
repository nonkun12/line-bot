# Neutrino-2 vs Gemma 4 comparison

This is an isolated, manually triggered model comparison. It does not change the production model, Goal Runtime, task queue, Recovery AI, dispatch permissions, or the 30-minute scheduler.

## What it measures

- The same four bounded prompts against both local OpenAI-compatible servers.
- Non-empty response rate, wall-clock latency, finish reason, and simple keyword-hit diagnostics.
- Full bounded responses are saved in the Actions artifact for human review.

Keyword hits are **not** semantic correctness scores. The result is a screening comparison, not proof that either model can complete an autonomous repository Loop.

## Runtime and cost boundary

Both models run sequentially on the same GitHub-hosted Ubuntu CPU runner. No hosted inference API or paid model endpoint is used. Model downloads and CPU runtime installation occur during the manually triggered workflow. The run has a 90-minute timeout.

Neutrino-2 is served by Fermion Research's own runtime; it is not a LiteRT-LM model. Its weights use Fermion Community License 1.1: personal, research, and educational use are free; some commercial use requires registration or a commercial license. Review the current license before any commercial use.

## Run

GitHub Actions -> **Neutrino-2 vs Gemma 4 comparison** -> **Run workflow**.

The workflow is `workflow_dispatch` only. Pull requests and pushes do not start model downloads or inference automatically.

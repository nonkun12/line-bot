from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = (
    ".github/workflows/distributed-autonomous-loop.yml",
    ".github/workflows/distributed-loop-auto-recovery.yml",
    ".github/workflows/orca-multi-lease-signed-admission.yml",
    ".github/workflows/recovery-ai-resume-review.yml",
    ".github/workflows/register-resume-review.yml",
)


def test_shared_recovery_writers_preserve_pending_runs():
    for relative in WORKFLOWS:
        workflow = (ROOT / relative).read_text(encoding="utf-8")
        concurrency = workflow.split("concurrency:", 1)[1].split("\njobs:", 1)[0]
        assert "group: recovery-ai-ledger-and-orca-admission" in concurrency, relative
        assert "cancel-in-progress: false" in concurrency, relative
        assert "queue: max" in concurrency, relative


def test_actionlint_queue_compatibility_ignores_are_narrowly_scoped():
    config = (ROOT / ".github" / "actionlint.yaml").read_text(encoding="utf-8")
    for relative in WORKFLOWS:
        assert f'"{relative}":' in config
    assert config.count('unexpected key "queue" for "concurrency" section') == 5

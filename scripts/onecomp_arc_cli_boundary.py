"""Exercise the standalone ARC CLI boundary without touching the production Loop.

Uses harmless child processes and a temporary archive. In particular, a
quota failure must pass through the child's exact output and exit status.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path


def cli(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "onecomp.compaction.cli",
            "--config",
            str(config),
            *args,
        ],
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="onecomp-cli-boundary-") as tmp:
        root = Path(tmp)
        config = root / "archive" / "config.json"
        initialized = cli(
            config,
            "init",
            "--inline-max-chars",
            "8",
            "--citation-head-chars",
            "10",
            "--citation-tail-chars",
            "10",
            "--max-archive-bytes",
            "16",
        )
        if initialized.returncode != 0:
            raise SystemExit(f"cli_init_failed:{initialized.stderr[-500:]}")

        # This output exceeds the 16-byte archive quota, so the CLI must fail
        # open: return the original interleaved stdout/stderr bytes and preserve
        # the child's exit code instead of returning a citation or masking it.
        child = (
            "import sys, time; "
            "sys.stdout.write('OUT-1\\n'); sys.stdout.flush(); "
            "time.sleep(0.05); "
            "sys.stderr.write('ERR-1\\n'); sys.stderr.flush(); "
            "sys.stdout.write('PAYLOAD-' + 'x' * 5000 + '\\n'); sys.stdout.flush(); "
            "raise SystemExit(7)"
        )
        failed_open = cli(
            config,
            "run",
            "--",
            sys.executable,
            "-c",
            child,
        )
        expected = "OUT-1\nERR-1\n" + "PAYLOAD-" + "x" * 5000 + "\n"
        if failed_open.returncode != 7:
            raise SystemExit(f"child_exit_status_not_preserved:{failed_open.returncode}")
        if failed_open.stdout != expected:
            raise SystemExit("archive_failure_did_not_preserve_exact_interleaved_output")
        if "archival failed, preserving full output" not in failed_open.stderr:
            raise SystemExit("archive_failure_not_reported")
        status = cli(config, "status")
        if status.returncode != 0 or json.loads(status.stdout)["archive"]["observations"] != 0:
            raise SystemExit("failed_archive_created_partial_observation")

        # A second independent archive with sufficient quota verifies that the
        # same CLI replaces verbose successful output with a recall citation.
        success_config = root / "success" / "config.json"
        initialized = cli(
            success_config,
            "init",
            "--inline-max-chars",
            "8",
            "--citation-head-chars",
            "10",
            "--citation-tail-chars",
            "10",
            "--max-archive-bytes",
            "10000",
        )
        if initialized.returncode != 0:
            raise SystemExit(f"success_cli_init_failed:{initialized.stderr[-500:]}")
        successful = cli(
            success_config,
            "run",
            "--",
            sys.executable,
            "-c",
            "print('SUCCESS-' + 'y' * 5000)",
        )
        if successful.returncode != 0:
            raise SystemExit(f"successful_child_status_changed:{successful.returncode}")
        if not successful.stdout.startswith("[onecomp ARC] Output archived exactly"):
            raise SystemExit("verbose_output_was_not_replaced_by_citation")
        status = cli(success_config, "status")
        if status.returncode != 0 or json.loads(status.stdout)["archive"]["observations"] != 1:
            raise SystemExit("successful_archive_not_committed_once")

    print("ONECOMP_ARC_CLI_BOUNDARY=PASS")
    print("ARCHIVE_FAILURE_FAIL_OPEN=PASS")
    print("INTERLEAVED_STDOUT_STDERR_PRESERVED=PASS")
    print("CHILD_EXIT_STATUS_PRESERVED=PASS")
    print("SUCCESSFUL_ARCHIVE_CITATION=PASS")
    print("PRODUCTION_LOOP_MODIFIED=false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.orca_signed_retry_admission import SIGNED_FIELDS, _canonical


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js unavailable")
def test_python_canonical_payload_matches_independent_javascript_oracle():
    # Exercise punctuation, quotes, backslashes, control escapes, and safe
    # integer boundaries under the exact ASCII-scalar signed profile.
    payload = {
        "schema_version": 1,
        "approval_id": "approval-interop-01",
        "nonce": "nonce-interop-01",
        "source_repository": "nonkun12/line-bot",
        "source_workflow": ".github/workflows/distributed-autonomous-loop.yml",
        "source_run_id": "50967952930",
        "source_run_attempt": 2,
        "source_sha": "a" * 40,
        "artifact_sha256": "b" * 64,
        "task_id": 'task-quote-"slash-\\-line\\n',
        "lease_id": "c" * 64,
        "queue_revision": 9007199254740991,
        "recovery_evidence_sha256": "d" * 64,
        "issued_at": "2026-12-22T12:00:00Z",
        "expires_at": "2026-12-22T12:15:00Z",
        "key_id": "recovery-key-01",
        "signature": "",
    }
    assert set(payload) == set(SIGNED_FIELDS) | {"signature"}
    python_bytes = _canonical(payload)
    oracle = Path(__file__).with_name("jcs_interop_oracle.js")
    completed = subprocess.run(
        ["node", str(oracle)],
        input=json.dumps({k: payload[k] for k in SIGNED_FIELDS}, ensure_ascii=False),
        text=True,
        capture_output=True,
        check=True,
    )
    assert python_bytes == completed.stdout.encode("utf-8")

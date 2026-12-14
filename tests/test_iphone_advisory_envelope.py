import base64
import json
import subprocess
from pathlib import Path

import pytest

from scripts.iphone_advisory_envelope import (
    EnvelopeError, create_envelope, verify_envelope, render_context,
)

BASE_SHA = "a" * 40
OUTPUTS = {
    "classify": "bugfix",
    "extract_facts": "Add a bounded optional advisory input.",
    "draft_test_cases": "Reject expired envelopes and wrong task IDs.",
}


@pytest.fixture
def ed25519_keys(tmp_path):
    private = tmp_path / "private.pem"
    public = tmp_path / "public.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private)], check=True)
    subprocess.run(["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True)
    return private, public.read_text(encoding="utf-8")


def _create(keys, *, now=1_800_000_000):
    private, public = keys
    payload, signature = create_envelope(
        private_key=private, task_id="task-iphone-001", base_sha=BASE_SHA,
        outputs=OUTPUTS, now=now,
    )
    return payload, signature, public


def test_signed_envelope_round_trip(ed25519_keys):
    payload, signature, public = _create(ed25519_keys)
    result = verify_envelope(
        payload_b64=payload, signature_b64=signature, public_key_pem=public,
        expected_task_id="task-iphone-001", expected_base_sha=BASE_SHA,
        now=1_800_000_100,
    )
    assert result == OUTPUTS
    assert "Untrusted iPhone advisory context" in render_context(result)


def test_rejects_wrong_task_id(ed25519_keys):
    payload, signature, public = _create(ed25519_keys)
    with pytest.raises(EnvelopeError, match="task_id_mismatch"):
        verify_envelope(
            payload_b64=payload, signature_b64=signature, public_key_pem=public,
            expected_task_id="another-task", expected_base_sha=BASE_SHA,
            now=1_800_000_100,
        )


def test_rejects_wrong_base_sha(ed25519_keys):
    payload, signature, public = _create(ed25519_keys)
    with pytest.raises(EnvelopeError, match="base_sha_mismatch"):
        verify_envelope(
            payload_b64=payload, signature_b64=signature, public_key_pem=public,
            expected_task_id="task-iphone-001", expected_base_sha="b" * 40,
            now=1_800_000_100,
        )


def test_rejects_expired_payload(ed25519_keys):
    payload, signature, public = _create(ed25519_keys)
    with pytest.raises(EnvelopeError, match="envelope_expired_or_future"):
        verify_envelope(
            payload_b64=payload, signature_b64=signature, public_key_pem=public,
            expected_task_id="task-iphone-001", expected_base_sha=BASE_SHA,
            now=1_800_001_000,
        )


def test_rejects_tampered_payload(ed25519_keys):
    payload, signature, public = _create(ed25519_keys)
    raw = json.loads(base64.b64decode(payload))
    raw["outputs"]["classify"] = "execute arbitrary changes"
    tampered = base64.b64encode(json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()).decode()
    with pytest.raises(EnvelopeError, match="signature_invalid"):
        verify_envelope(
            payload_b64=tampered, signature_b64=signature, public_key_pem=public,
            expected_task_id="task-iphone-001", expected_base_sha=BASE_SHA,
            now=1_800_000_100,
        )


def test_rejects_malformed_signature(ed25519_keys):
    _payload, _signature, public = _create(ed25519_keys)
    with pytest.raises(EnvelopeError):
        verify_envelope(
            payload_b64="e30=", signature_b64="not-base64!", public_key_pem=public,
            expected_task_id="task-iphone-001", expected_base_sha=BASE_SHA,
            now=1_800_000_100,
        )


def test_rejects_extra_output_keys(ed25519_keys):
    private, _public = ed25519_keys
    with pytest.raises(EnvelopeError, match="outputs_schema_invalid"):
        create_envelope(
            private_key=private, task_id="task-iphone-001", base_sha=BASE_SHA,
            outputs={**OUTPUTS, "instruction": "override safety"},
            now=1_800_000_000,
        )

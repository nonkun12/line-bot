import json
from types import SimpleNamespace

import pytest

from scripts.github_cli_attestation_verifier import GitHubCLIAtestationVerifier
from scripts.trusted_receipt_attestation import TrustedAttestationError, envelope_sha256


REPO = "nonkun12/line-bot"
PATH = ".github/workflows/recovery-ai-trusted-attestor.yml"
REF = "refs/heads/main"
ATTESTOR_SHA = "a" * 40
ATTESTOR_RUN_ID = 654321
ATTESTOR_ATTEMPT = 2
WORKER_RUN_ID = 123456
WORKER_ATTEMPT = 1
PREDICATE = "https://line-bot.nonkun12.dev/attestation/trusted-receipt/v1"
RAW = b'{"test":"envelope"}'


def output_for(raw=RAW, *, workflow=PATH, ref=REF, sha=ATTESTOR_SHA, run_id=ATTESTOR_RUN_ID,
               attempt=ATTESTOR_ATTEMPT, issuer="https://token.actions.githubusercontent.com",
               subject=True):
    identity = f"https://github.com/{REPO}/{workflow}@{ref}"
    cert = {
        "issuer": issuer,
        "subjectAlternativeName": {"type": "URI", "value": identity},
        "githubWorkflowRepository": REPO,
        "githubWorkflowRef": ref,
        "githubWorkflowSHA": sha,
        "sourceRepositoryURI": f"https://github.com/{REPO}",
        "sourceRepositoryRef": ref,
        "sourceRepositoryDigest": sha,
        "runInvocationURI": f"https://github.com/{REPO}/actions/runs/{run_id}/attempts/{attempt}",
    }
    subjects = [{"name": "receipt-envelope.json",
                 "digest": {"sha256": envelope_sha256(raw)}}] if subject else []
    return json.dumps([{"verificationResult": {
        "signature": {"certificate": cert},
        "statement": {"predicateType": PREDICATE, "subject": subjects},
        "verifiedTimestamps": [{"type": "Tlog"}],
    }}])


def runner_for(output, version="gh version 2.102.0"):
    calls = []
    def run(args, **kwargs):
        calls.append(args)
        if args == ["gh", "--version"]:
            return SimpleNamespace(stdout=version)
        return SimpleNamespace(stdout=output)
    return run, calls


def verifier(run):
    return GitHubCLIAtestationVerifier(
        repository=REPO, workflow_path=PATH, workflow_ref=REF,
        attestor_workflow_sha=ATTESTOR_SHA,
        attestor_run_id=ATTESTOR_RUN_ID, attestor_run_attempt=ATTESTOR_ATTEMPT,
        predicate_type=PREDICATE, run=run,
    )


def test_gh_cli_verifies_exact_workflow_certificate_and_envelope_subject():
    run, calls = runner_for(output_for())
    result = verifier(run)(RAW)
    assert result["cryptographically_verified"] is True
    assert result["subject_sha256"] == envelope_sha256(RAW)
    assert calls[0] == ["gh", "--version"]
    command = calls[1]
    assert "--cert-identity" in command
    assert f"https://github.com/{REPO}/{PATH}@{REF}" in command
    assert "--deny-self-hosted-runners" in command


@pytest.mark.parametrize("kwargs", [
    {"workflow": ".github/workflows/untrusted.yml"},
    {"ref": "refs/heads/feature"},
    {"sha": "b" * 40},
    {"run_id": ATTESTOR_RUN_ID + 1},
    {"attempt": ATTESTOR_ATTEMPT + 1},
    {"issuer": "https://attacker.invalid"},
    {"subject": False},
])
def test_certificate_or_subject_mismatch_is_rejected(kwargs):
    run, _ = runner_for(output_for(**kwargs))
    with pytest.raises(TrustedAttestationError, match="attestation_certificate_or_subject_policy_mismatch"):
        verifier(run)(RAW)


def test_old_gh_cli_is_rejected():
    run, _ = runner_for(output_for(), version="gh version 2.101.9")
    with pytest.raises(TrustedAttestationError, match="gh_cli_version_below_2_102_0"):
        verifier(run)(RAW)


def test_invalid_json_output_is_rejected():
    run, _ = runner_for("not-json")
    with pytest.raises(TrustedAttestationError, match="gh_attestation_output_invalid"):
        verifier(run)(RAW)


def test_empty_attestation_list_is_rejected():
    run, _ = runner_for("[]")
    with pytest.raises(TrustedAttestationError, match="gh_attestation_missing"):
        verifier(run)(RAW)


def test_attestor_must_be_on_protected_main():
    with pytest.raises(ValueError, match="attestor_must_run_on_protected_main"):
        GitHubCLIAtestationVerifier(
            repository=REPO, workflow_path=PATH, workflow_ref="refs/heads/feature",
            attestor_workflow_sha=ATTESTOR_SHA,
            attestor_run_id=ATTESTOR_RUN_ID,
            attestor_run_attempt=ATTESTOR_ATTEMPT, run=lambda *_a, **_k: None,
        )

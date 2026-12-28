"""Boundary tests for run-bound Orca budget evidence retrieval."""
import base64
import json
import unittest
import urllib.error
from datetime import datetime, timezone
from unittest.mock import patch

from scripts.orca_budget_evidence import BudgetEvidenceError, load_latest_budget_evidence


SHA = "9f296d0530fa46bc04b320965ba815f432291468"
RUN_ID = 48512680339
ATTEMPT = 1
NOW = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
ARCHIVE = base64.b64decode(
    "UEsDBBQAAAAIADtKil31v4S/KgAAACgAAAAQAAAAYXR0ZXN0YXRpb24uanNvbqtWKk7OSM1NVLJSUMovSk7UTSpNSU8t0U0sKUktLkksyczP0y0zVKoFAFBLAQIUAxQAAAAIADtKil31v4S/KgAAACgAAAAQAAAAAAAAAAAAAACAAQAAAABhdHRlc3RhdGlvbi5qc29uUEsFBgAAAAABAAEAPgAAAFgAAAAAAA=="
)


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, limit):
        return self.payload[:limit]


def run_record(**overrides):
    value = {
        "id": RUN_ID,
        "run_attempt": ATTEMPT,
        "event": "workflow_dispatch",
        "head_branch": "main",
        "head_sha": SHA,
        "status": "completed",
        "conclusion": "success",
    }
    value.update(overrides)
    return value


def artifact_record(**overrides):
    value = {
        "id": 16387755108,
        "name": f"orca-budget-attestation-{RUN_ID}-{ATTEMPT}",
        "expired": False,
        "expires_at": "2026-12-17T09:16:03Z",
        "archive_download_url": "https://api.github.com/repos/nonkun12/line-bot/actions/artifacts/16387755108/zip",
        "workflow_run": {"head_sha": SHA},
    }
    value.update(overrides)
    return value


class ArtifactRedirectBoundaryTests(unittest.TestCase):
    def test_strips_authorization_on_cross_host_https_redirect(self):
        from scripts.orca_budget_evidence import _SafeArtifactRedirectHandler

        request = urllib.request.Request(
            "https://api.github.com/repos/nonkun12/line-bot/actions/artifacts/1/zip",
            headers={"Authorization": "Bearer secret"},
        )
        redirected = _SafeArtifactRedirectHandler().redirect_request(
            request, None, 302, "Found", {}, "https://artifact-storage.example/signed.zip"
        )
        self.assertNotIn("Authorization", redirected.headers)
        self.assertNotIn("Authorization", redirected.unredirected_hdrs)

    def test_preserves_authorization_for_same_host_redirect(self):
        from scripts.orca_budget_evidence import _SafeArtifactRedirectHandler

        request = urllib.request.Request(
            "https://api.github.com/repos/nonkun12/line-bot/actions/artifacts/1/zip",
            headers={"Authorization": "Bearer secret"},
        )
        redirected = _SafeArtifactRedirectHandler().redirect_request(
            request, None, 302, "Found", {},
            "https://api.github.com/repos/nonkun12/line-bot/actions/artifacts/1/zip?download=1",
        )
        self.assertEqual(redirected.headers.get("Authorization"), "Bearer secret")

    def test_rejects_insecure_artifact_redirect(self):
        from scripts.orca_budget_evidence import _SafeArtifactRedirectHandler

        request = urllib.request.Request("https://api.github.com/artifact", headers={"Authorization": "Bearer secret"})
        redirected = _SafeArtifactRedirectHandler().redirect_request(
            request, None, 302, "Found", {}, "http://artifact-storage.example/file.zip"
        )
        self.assertIsNone(redirected)


class BudgetEvidenceTests(unittest.TestCase):
    def load(self, responses):
        calls = []

        def opener(request, timeout):
            calls.append((request.full_url, timeout))
            if not responses:
                raise AssertionError("unexpected HTTP request")
            return Response(responses.pop(0))

        return load_latest_budget_evidence(
            token="token",
            repository="nonkun12/line-bot",
            expected_sha=SHA,
            opener=opener,
            now=NOW,
        ), calls

    def test_accepts_only_exact_successful_dispatch_and_matching_artifact(self):
        responses = [
            json.dumps({"workflow_runs": [run_record()]}).encode(),
            json.dumps({"artifacts": [artifact_record()]}).encode(),
            ARCHIVE,
        ]
        with patch(
            "scripts.orca_budget_evidence.validate_attestation",
            return_value={"verified": True},
        ) as validate:
            result, calls = self.load(responses)
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["run_id"], str(RUN_ID))
        self.assertEqual(result["base_sha"], SHA)
        self.assertEqual(result["artifact_id"], 16387755108)
        self.assertEqual(len(calls), 3)
        validate.assert_called_once()

    def test_rejects_different_sha_without_falling_back(self):
        responses = [json.dumps({"workflow_runs": [run_record(head_sha="a" * 40)]}).encode()]
        with self.assertRaisesRegex(BudgetEvidenceError, "budget_attestation_for_current_sha_missing"):
            self.load(responses)

    def test_accepts_successful_main_push_and_matching_artifact(self):
        responses = [
            json.dumps({"workflow_runs": [run_record(event="push")]}).encode(),
            json.dumps({"artifacts": [artifact_record()]}).encode(),
            ARCHIVE,
        ]
        with patch(
            "scripts.orca_budget_evidence.validate_attestation",
            return_value={"verified": True},
        ) as validate:
            result, calls = self.load(responses)
        self.assertEqual(result["status"], "VERIFIED")
        self.assertEqual(result["run_id"], str(RUN_ID))
        self.assertEqual(len(calls), 3)
        validate.assert_called_once()

    def test_rejects_unsupported_event(self):
        responses = [json.dumps({"workflow_runs": [run_record(event="schedule")]}).encode()]
        with self.assertRaisesRegex(BudgetEvidenceError, "budget_attestation_for_current_sha_missing"):
            self.load(responses)

    def test_rejects_untrusted_artifact_host(self):
        responses = [
            json.dumps({"workflow_runs": [run_record()]}).encode(),
            json.dumps({"artifacts": [artifact_record(archive_download_url="https://attacker.example/file.zip")]}).encode(),
        ]
        with self.assertRaisesRegex(BudgetEvidenceError, "budget_artifact_url_unsafe"):
            self.load(responses)

    def test_rejects_expired_artifact_before_download(self):
        responses = [
            json.dumps({"workflow_runs": [run_record()]}).encode(),
            json.dumps({"artifacts": [artifact_record(expires_at="2026-12-09T00:00:00Z")]}).encode(),
        ]
        with self.assertRaisesRegex(BudgetEvidenceError, "budget_artifact_expired"):
            self.load(responses)

    def test_reports_safe_http_status_for_artifact_download_failure(self):
        responses = [
            json.dumps({"workflow_runs": [run_record()]}).encode(),
            json.dumps({"artifacts": [artifact_record()]}).encode(),
        ]

        def opener(request, timeout):
            if responses:
                return Response(responses.pop(0))
            raise urllib.error.HTTPError(request.full_url, 403, "forbidden", {}, None)

        with self.assertRaisesRegex(BudgetEvidenceError, "budget_artifact_download_http_403"):
            load_latest_budget_evidence(
                token="token",
                repository="nonkun12/line-bot",
                expected_sha=SHA,
                opener=opener,
                now=NOW,
            )

    def test_rejects_invalid_zip(self):
        responses = [
            json.dumps({"workflow_runs": [run_record()]}).encode(),
            json.dumps({"artifacts": [artifact_record()]}).encode(),
            b"not a zip archive",
        ]
        with self.assertRaisesRegex(BudgetEvidenceError, "budget_artifact_archive_invalid"):
            self.load(responses)

    def test_rejects_invalid_configuration(self):
        with self.assertRaisesRegex(BudgetEvidenceError, "budget_evidence_configuration_invalid"):
            load_latest_budget_evidence(
                token="token",
                repository="nonkun12/line-bot",
                expected_sha="short",
                opener=lambda *_args, **_kwargs: self.fail("network must not be called"),
                now=NOW,
            )


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from scripts import qwen25vl_text_probe as probe


class _Response:
    def __init__(self, value: dict):
        self.value = json.dumps(value).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.value


class Qwen25VLTextProbeTests(unittest.TestCase):
    def test_rejects_remote_endpoint(self):
        with self.assertRaisesRegex(probe.TextProbeError, "loopback"):
            probe.analyze_text("log", base_url="https://example.com")

    def test_rejects_empty_or_oversized_input(self):
        with self.assertRaisesRegex(probe.TextProbeError, "empty"):
            probe.analyze_text("  ")
        with self.assertRaisesRegex(probe.TextProbeError, "20000"):
            probe.analyze_text("x" * (probe.MAX_INPUT_CHARS + 1))

    def test_rejects_unsupported_task(self):
        with self.assertRaisesRegex(probe.TextProbeError, "unsupported"):
            probe.analyze_text("code", task="execute")

    def test_requires_exact_model_tag(self):
        with patch.object(probe, "_request_json", return_value={"models": [{"name": "qwen2.5vl:3b"}]}):
            with self.assertRaisesRegex(probe.TextProbeError, "exact_tag"):
                probe.analyze_text("log")

    def test_returns_advisory_without_permissions(self):
        responses = [
            {"models": [{"name": probe.MODEL}]},
            {"message": {"content": "原因候補は入力検証です。"}},
        ]
        calls = []

        def fake_request(url, **kwargs):
            calls.append((url, kwargs))
            return responses.pop(0)

        with patch.object(probe, "_request_json", side_effect=fake_request):
            result = probe.analyze_text("ValueError in parser", task="debug")

        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["source"], "model_advisory")
        self.assertFalse(result["verified"])
        self.assertTrue(result["requires_human_review"])
        self.assertTrue(all(value is False for value in result["permissions"].values()))
        self.assertEqual(result["analysis"], "原因候補は入力検証です。")
        payload = calls[1][1]["payload"]
        self.assertEqual(payload["model"], probe.MODEL)
        self.assertEqual(payload["keep_alive"], 0)
        self.assertEqual(payload["options"]["temperature"], 0)

    def test_empty_response_is_blocked(self):
        responses = [
            {"models": [{"name": probe.MODEL}]},
            {"message": {"content": " "}},
        ]
        with patch.object(probe, "_request_json", side_effect=responses):
            with self.assertRaisesRegex(probe.TextProbeError, "response_empty"):
                probe.analyze_text("some log")


if __name__ == "__main__":
    unittest.main()

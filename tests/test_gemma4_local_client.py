from __future__ import annotations

import json
import unittest
from io import BytesIO
from unittest.mock import patch

from scripts.gemma4_local_client import (
    Gemma4LocalError,
    generate_improvement_proposal,
    generate_text,
)


class _Response:
    def __init__(self, payload: dict):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.payload


class Gemma4LocalClientTests(unittest.TestCase):
    @patch("scripts.gemma4_local_client.urlopen")
    def test_posts_to_local_litert_and_returns_non_authorizing_result(self, mocked):
        mocked.return_value = _Response({
            "model": "gemma4-e2b",
            "choices": [{"message": {"content": "分析結果"}}],
            "usage": {"total_tokens": 12},
        })
        result = generate_text("loop failure summary")
        request = mocked.call_args.args[0]
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(request.full_url, "http://127.0.0.1:9379/v1/chat/completions")
        self.assertEqual(body["model"], "gemma4-e2b")
        self.assertEqual(result["content"], "分析結果")
        self.assertFalse(result["execution_authorized"])
        self.assertFalse(result["patch_authorized"])
        self.assertFalse(result["dispatch_allowed"])
        self.assertFalse(result["merge_deploy_authorized"])

    @patch("scripts.gemma4_local_client.urlopen")
    def test_rejects_non_local_endpoint_before_network(self, mocked):
        with self.assertRaisesRegex(Gemma4LocalError, "endpoint_must_be_localhost_http"):
            generate_text("hello", base_url="https://example.com/v1")
        mocked.assert_not_called()

    @patch("scripts.gemma4_local_client.urlopen")
    def test_improvement_proposal_is_non_executable(self, mocked):
        mocked.return_value = _Response({
            "choices": [{"message": {"content": "{\"bottleneck\":\"queue\"}"}}],
        })
        result = generate_improvement_proposal({"status": "BLOCKED"})
        self.assertTrue(result["proposal_only"])
        self.assertFalse(result["execution_authorized"])
        request_body = json.loads(mocked.call_args.args[0].data.decode("utf-8"))
        self.assertIn("non-executable proposal", request_body["messages"][1]["content"])

    def test_rejects_invalid_prompt_and_token_limit(self):
        with self.assertRaisesRegex(Gemma4LocalError, "invalid_prompt"):
            generate_text(" ")
        with self.assertRaisesRegex(Gemma4LocalError, "invalid_max_tokens"):
            generate_text("hello", max_tokens=5000)


if __name__ == "__main__":
    unittest.main()

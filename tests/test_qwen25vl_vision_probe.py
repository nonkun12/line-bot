from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import qwen25vl_vision_probe as probe


class _FakeResponse:
    def __init__(self, payload: dict):
        self.payload = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


class Qwen25VLVisionProbeTests(unittest.TestCase):
    def test_rejects_non_loopback_endpoint(self):
        with self.assertRaisesRegex(probe.VisionProbeError, "loopback"):
            probe._validated_base_url("https://example.com")

    def test_rejects_wrong_image_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "sample.gif"
            image.write_bytes(b"not-an-image")
            with self.assertRaisesRegex(probe.VisionProbeError, "jpg_png_or_webp"):
                probe.verify_image_input(image)

    def test_requires_exact_installed_model_tag(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "sample.png"
            image.write_bytes(b"png-bytes")
            with patch.object(probe, "_get_json", return_value={"models": [{"name": "qwen2.5vl:3b"}]}):
                with self.assertRaisesRegex(probe.VisionProbeError, "exact_tag"):
                    probe.verify_image_input(image)

    def test_sends_image_to_exact_model_and_returns_description(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "sample.png"
            image_bytes = b"small-image-fixture"
            image.write_bytes(image_bytes)
            tags = _FakeResponse({"models": [{"name": probe.MODEL}]})
            chat = _FakeResponse({"message": {"content": "画像には赤い車があります。"}})
            captured = []

            def fake_urlopen(request, timeout):
                captured.append((request, timeout))
                return tags if request.full_url.endswith("/api/tags") else chat

            with patch.object(probe, "urlopen", side_effect=fake_urlopen):
                result = probe.verify_image_input(image)

            self.assertEqual(result["status"], "PASS")
            self.assertEqual(result["model"], "qwen2.5vl:7b")
            self.assertEqual(result["description"], "画像には赤い車があります。")
            self.assertEqual(len(captured), 2)
            request_body = json.loads(captured[1][0].data.decode("utf-8"))
            self.assertEqual(request_body["model"], probe.MODEL)
            self.assertEqual(request_body["keep_alive"], 0)
            self.assertEqual(
                request_body["messages"][0]["images"],
                [base64.b64encode(image_bytes).decode("ascii")],
            )

    def test_empty_model_response_is_blocked(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "sample.jpg"
            image.write_bytes(b"image")
            with patch.object(probe, "_get_json", return_value={"models": [{"name": probe.MODEL}]}), patch.object(
                probe, "_post_json", return_value={"message": {"content": " "}}
            ):
                with self.assertRaisesRegex(probe.VisionProbeError, "response_empty"):
                    probe.verify_image_input(image)


if __name__ == "__main__":
    unittest.main()

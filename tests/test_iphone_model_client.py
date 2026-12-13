import json
import unittest
from unittest.mock import patch

from core.iphone_model_client import (
    IPHONE_ONDEVICE_URL,
    IPhoneModelError,
    IPhoneOnDeviceClient,
    _validate_endpoint,
)


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self, _limit):
        return json.dumps(self.payload).encode("utf-8")


class _Opener:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.request = None
        self.timeout = None

    def open(self, req, timeout):
        self.request = req
        self.timeout = timeout
        if self.error:
            raise self.error
        return self.response


class IPhoneEndpointTests(unittest.TestCase):
    def test_only_exact_https_endpoint_is_allowed(self):
        self.assertEqual(_validate_endpoint(IPHONE_ONDEVICE_URL), IPHONE_ONDEVICE_URL)
        for endpoint in (
            "http://169.254.62.41:11434",
            "https://127.0.0.1:11434",
            "https://169.254.62.42:11434",
            "https://169.254.62.41:11435",
            "https://user:pass@169.254.62.41:11434",
            "https://169.254.62.41:11434/path",
            "https://169.254.62.41:11434/?token=x",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(IPhoneModelError):
                    _validate_endpoint(endpoint)

    def test_api_key_is_required(self):
        with self.assertRaisesRegex(IPhoneModelError, "api_key_missing"):
            IPhoneOnDeviceClient("")

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_chat_uses_bearer_auth_and_ollama_api(self, build_opener, ssl_context):
        opener = _Opener(_Response({"message": {"content": "iPhone worker ready"}, "done": True}))
        build_opener.return_value = opener
        client = IPhoneOnDeviceClient("secret-token")
        result = client.chat.completions.create(
            model="qwen3-4b",
            messages=[{"role": "user", "content": "ping"}],
        )
        self.assertEqual(result.choices[0].message.content, "iPhone worker ready")
        self.assertEqual(opener.request.full_url, IPHONE_ONDEVICE_URL + "/api/chat")
        self.assertEqual(opener.request.get_header("Authorization"), "Bearer secret-token")
        payload = json.loads(opener.request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "qwen3-4b")
        self.assertFalse(payload["stream"])
        self.assertFalse(payload["think"])
        ssl_context.assert_called_once_with(cafile=None)

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_tls_ca_bundle_is_passed_without_disabling_verification(self, build_opener, ssl_context):
        build_opener.return_value = _Opener(_Response({"message": {"content": "ok"}}))
        IPhoneOnDeviceClient("key", ca_bundle="/trusted/iphone-ca.pem")
        ssl_context.assert_called_once_with(cafile="/trusted/iphone-ca.pem")

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_model_mismatch_is_rejected(self, build_opener, _ssl_context):
        build_opener.return_value = _Opener(_Response({"message": {"content": "unused"}}))
        client = IPhoneOnDeviceClient("key")
        with self.assertRaisesRegex(IPhoneModelError, "name_mismatch"):
            client.chat.completions.create(model="qwen3:14b", messages=[{"role": "user", "content": "x"}])

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_request_error_does_not_leak_api_key(self, build_opener, _ssl_context):
        build_opener.return_value = _Opener(error=OSError("failed with secret-token"))
        client = IPhoneOnDeviceClient("secret-token")
        with self.assertRaises(IPhoneModelError) as raised:
            client.chat.completions.create(model="qwen3-4b", messages=[{"role": "user", "content": "x"}])
        self.assertNotIn("secret-token", str(raised.exception))


if __name__ == "__main__":
    unittest.main()

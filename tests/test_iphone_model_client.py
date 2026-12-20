import hashlib
import json
import os
import ssl
import unittest
from urllib import request
from unittest.mock import patch

from core.iphone_model_client import (
    IPHONE_ONDEVICE_CERT_SHA256,
    IPHONE_ONDEVICE_URL,
    IPhoneModelError,
    IPhoneOnDeviceClient,
    _PinnedHTTPSConnection,
    _validate_endpoint,
    create_iphone_model_client_from_env,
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


class _FakeSocket:
    def __init__(self, certificate):
        self.certificate = certificate
        self.closed = False

    def getpeercert(self, binary_form=False):
        return self.certificate if binary_form else {}

    def close(self):
        self.closed = True


class IPhoneEndpointTests(unittest.TestCase):
    def test_only_https_ipv4_link_local_endpoint_on_fixed_port_is_allowed(self):
        self.assertEqual(_validate_endpoint(IPHONE_ONDEVICE_URL), IPHONE_ONDEVICE_URL)
        self.assertEqual(
            _validate_endpoint("https://169.254.42.216:11434/"),
            "https://169.254.42.216:11434",
        )
        for endpoint in (
            "http://169.254.42.215:11434",
            "https://127.0.0.1:11434",
            "https://192.168.0.10:11434",
            "https://example.com:11434",
            "https://169.254.42.215:11435",
            "https://169.254.42.215",
            "https://[fe80::1]:11434",
            "https://user:pass@169.254.42.215:11434",
            "https://169.254.42.215:11434/path",
            "https://169.254.42.215:11434/?token=x",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaises(IPhoneModelError):
                    _validate_endpoint(endpoint)

    def test_api_key_is_required(self):
        with self.assertRaisesRegex(IPhoneModelError, "api_key_missing"):
            IPhoneOnDeviceClient("")

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_chat_uses_bearer_auth_and_openai_compatible_api(self, build_opener, ssl_context):
        opener = _Opener(_Response({"choices": [{"message": {"content": "iPhone worker ready"}, "finish_reason": "stop"}]}))
        build_opener.return_value = opener
        context = ssl_context.return_value
        context.verify_mode = ssl.CERT_REQUIRED
        client = IPhoneOnDeviceClient("secret-token")
        result = client.chat.completions.create(
            model="qwen3-4b",
            messages=[{"role": "user", "content": "ping"}],
        )
        self.assertEqual(result.choices[0].message.content, "iPhone worker ready")
        self.assertEqual(opener.request.full_url, IPHONE_ONDEVICE_URL + "/v1/chat/completions")
        self.assertEqual(opener.request.get_header("Authorization"), "Bearer secret-token")
        payload = json.loads(opener.request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "qwen3-4b")
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["max_tokens"], 1024)
        self.assertEqual(payload["temperature"], 0.0)
        self.assertNotIn("options", payload)
        self.assertNotIn("think", payload)
        self.assertEqual(opener.timeout, 120.0)
        self.assertFalse(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        ssl_context.assert_called_once_with(cafile=None)

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_tls_ca_bundle_is_passed_and_verification_is_not_disabled(self, build_opener, ssl_context):
        build_opener.return_value = _Opener(_Response({"choices": [{"message": {"content": "ok"}}]}))
        context = ssl_context.return_value
        context.verify_mode = ssl.CERT_REQUIRED
        IPhoneOnDeviceClient("key", ca_bundle="/trusted/iphone-ca.pem")
        ssl_context.assert_called_once_with(cafile="/trusted/iphone-ca.pem")
        self.assertFalse(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_certificate_fingerprint_is_pinned_before_request(self):
        cert = b"observed certificate bytes"
        fake_socket = _FakeSocket(cert)
        connection = _PinnedHTTPSConnection(
            "169.254.42.215",
            expected_fingerprint=hashlib.sha256(cert).hexdigest(),
        )
        with patch("http.client.HTTPSConnection.connect", autospec=True) as connect:
            connect.side_effect = lambda instance: setattr(instance, "sock", fake_socket)
            connection.connect()
        self.assertFalse(fake_socket.closed)

    def test_missing_peer_certificate_fails_closed(self):
        fake_socket = _FakeSocket(None)
        connection = _PinnedHTTPSConnection(
            "169.254.42.215", expected_fingerprint=IPHONE_ONDEVICE_CERT_SHA256
        )
        with patch("http.client.HTTPSConnection.connect", autospec=True) as connect:
            connect.side_effect = lambda instance: setattr(instance, "sock", fake_socket)
            with self.assertRaisesRegex(IPhoneModelError, "certificate_missing"):
                connection.connect()
        self.assertTrue(fake_socket.closed)

    def test_certificate_pin_mismatch_fails_closed(self):
        fake_socket = _FakeSocket(b"untrusted certificate")
        connection = _PinnedHTTPSConnection(
            "169.254.42.215",
            expected_fingerprint=IPHONE_ONDEVICE_CERT_SHA256,
        )
        with patch("http.client.HTTPSConnection.connect", autospec=True) as connect:
            connect.side_effect = lambda instance: setattr(instance, "sock", fake_socket)
            with self.assertRaisesRegex(IPhoneModelError, "certificate_pin_mismatch"):
                connection.connect()
        self.assertTrue(fake_socket.closed)

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_model_mismatch_is_rejected(self, build_opener, ssl_context):
        ssl_context.return_value.verify_mode = ssl.CERT_REQUIRED
        build_opener.return_value = _Opener(_Response({"choices": [{"message": {"content": "unused"}}]}))
        client = IPhoneOnDeviceClient("key")
        with self.assertRaisesRegex(IPhoneModelError, "name_mismatch"):
            client.chat.completions.create(model="qwen3:14b", messages=[{"role": "user", "content": "x"}])

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_request_error_does_not_leak_api_key(self, build_opener, ssl_context):
        ssl_context.return_value.verify_mode = ssl.CERT_REQUIRED
        build_opener.return_value = _Opener(error=OSError("failed with secret-token"))
        client = IPhoneOnDeviceClient("secret-token")
        with self.assertRaises(IPhoneModelError) as raised:
            client.chat.completions.create(model="qwen3-4b", messages=[{"role": "user", "content": "x"}])
        self.assertNotIn("secret-token", str(raised.exception))

    @patch("core.iphone_model_client.ssl.create_default_context")
    @patch("core.iphone_model_client.request.build_opener")
    def test_environment_endpoint_is_used_and_validated(self, build_opener, ssl_context):
        ssl_context.return_value.verify_mode = ssl.CERT_REQUIRED
        build_opener.return_value = _Opener(_Response({"message": {"content": "ok"}}))
        with patch.dict(os.environ, {
            "RSI_IPHONE_API_KEY": "key",
            "RSI_IPHONE_BASE_URL": "https://169.254.42.215:11434",
        }, clear=True):
            client = create_iphone_model_client_from_env()
        self.assertEqual(client.base_url, "https://169.254.42.215:11434")

    def test_environment_rejects_empty_api_key_and_endpoint(self):
        for env in (
            {"RSI_IPHONE_API_KEY": "", "RSI_IPHONE_BASE_URL": IPHONE_ONDEVICE_URL},
            {"RSI_IPHONE_API_KEY": "key", "RSI_IPHONE_BASE_URL": ""},
        ):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(IPhoneModelError):
                    create_iphone_model_client_from_env()

    def test_invalid_ca_bundle_is_rejected(self):
        with patch.dict(os.environ, {
            "RSI_IPHONE_API_KEY": "key",
            "RSI_IPHONE_BASE_URL": IPHONE_ONDEVICE_URL,
            "RSI_IPHONE_CA_BUNDLE": "/definitely/missing/iphone-ca.pem",
        }, clear=True):
            with self.assertRaisesRegex(IPhoneModelError, "ca_bundle_invalid"):
                create_iphone_model_client_from_env()

    @patch("core.iphone_model_client.ssl.create_default_context")
    def test_opener_installs_proxy_redirect_and_pinned_tls_handlers(self, ssl_context):
        ssl_context.return_value.verify_mode = ssl.CERT_REQUIRED
        client = IPhoneOnDeviceClient("key")
        handlers = client.opener.handlers
        # urllib omits ProxyHandler({}) from opener.handlers because it has no
        # proxy_open method; assert no effective proxy handler is installed.
        self.assertFalse(any(callable(getattr(h, "proxy_open", None)) for h in handlers))
        self.assertTrue(any(isinstance(h, request.HTTPRedirectHandler) for h in handlers))
        self.assertTrue(any(isinstance(h, __import__("core.iphone_model_client", fromlist=["_PinnedHTTPSHandler"])._PinnedHTTPSHandler) for h in handlers))

    def test_environment_endpoint_rejects_non_link_local_hosts(self):
        with patch.dict(os.environ, {
            "RSI_IPHONE_API_KEY": "key",
            "RSI_IPHONE_BASE_URL": "https://127.0.0.1:11434",
        }, clear=True):
            with self.assertRaisesRegex(IPhoneModelError, "endpoint_not_allowed"):
                create_iphone_model_client_from_env()


if __name__ == "__main__":
    unittest.main()

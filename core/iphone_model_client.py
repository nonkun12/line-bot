"""Fail-closed client for the iPhone OnDevice Ollama-compatible API.

Endpoint rationale:
- The iPhone's USB/network link-local address is assigned by the active
  connection and has changed between observed sessions (169.254.62.41 and
  169.254.42.215). The endpoint is therefore configurable instead of treating
  one observed address as a durable device identity.
- The configurable destination is restricted to IPv4 link-local addresses
  and TCP port 11434. This is a network-scope restriction, not device
  authentication: another link-local host could still be addressed.
- Device authentication is provided by validating the supplied CA bundle and
  pinning the exact observed leaf-certificate SHA-256 fingerprint. The API
  key is sent only after TLS setup and the certificate pin check succeed.
- The exact default below is the endpoint observed on the current iPhone
  connection; it is a convenience default, not a stable address guarantee.

The iPhone currently presents a self-signed certificate without a SAN. This
client therefore validates the certificate chain against the supplied CA
bundle and pins the exact observed leaf-certificate SHA-256 fingerprint.
Hostname checking alone is disabled; certificate verification is not.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import ssl
from types import SimpleNamespace
from urllib import error, request
from urllib.parse import urlsplit

# Current observed USB/network endpoint; override with RSI_IPHONE_BASE_URL
# when the iPhone receives a different link-local address.
IPHONE_ONDEVICE_URL = "https://169.254.42.215:11434"
IPHONE_ONDEVICE_MODEL = "qwen3-4b"
# SHA-256 of the OnDevice certificate observed on the iPhone connection.
IPHONE_ONDEVICE_CERT_SHA256 = (
    "e7500ac4b7503bd64023dd7bb92b27cbcaf825a58fc338f50d7353135a9a9656"
)
_MAX_RESPONSE_BYTES = 2_000_000


class IPhoneModelError(RuntimeError):
    """Safe, non-secret-bearing iPhone model client error."""


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, expected_fingerprint, **kwargs):
        super().__init__(host, **kwargs)
        self._expected_fingerprint = expected_fingerprint

    def connect(self):
        # HTTPSConnection completes TLS before returning. The request body and
        # Authorization header are not sent until this method returns.
        super().connect()
        certificate = self.sock.getpeercert(binary_form=True)
        if not certificate:
            self.close()
            raise IPhoneModelError("iphone_model_certificate_missing")
        actual = hashlib.sha256(certificate).hexdigest()
        if not hmac.compare_digest(actual, self._expected_fingerprint):
            self.close()
            raise IPhoneModelError("iphone_model_certificate_pin_mismatch")


class _PinnedHTTPSHandler(request.HTTPSHandler):
    def __init__(self, *, context, expected_fingerprint):
        super().__init__(context=context)
        self._expected_fingerprint = expected_fingerprint

    def https_open(self, req):
        fingerprint = self._expected_fingerprint
        return self.do_open(
            lambda host, **kwargs: _PinnedHTTPSConnection(
                host, expected_fingerprint=fingerprint, **kwargs
            ),
            req,
            context=self._context,
        )


def _redirect_blocker():
    class NoRedirect(request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            raise IPhoneModelError("iphone_model_redirect_blocked")
    return NoRedirect()


def _validate_endpoint(base_url: str) -> str:
    """Allow only HTTPS to IPv4 link-local:11434.

    Link-local scope accommodates address reassignment across USB/network
    sessions. It does not authenticate the peer; the pinned TLS certificate
    check in _PinnedHTTPSConnection is the device-identity boundary.
    """
    try:
        parsed = urlsplit(base_url)
        port = parsed.port
        address = ipaddress.ip_address(parsed.hostname or "")
    except (TypeError, ValueError):
        raise IPhoneModelError("iphone_model_endpoint_invalid") from None
    if (
        parsed.scheme != "https"
        or address.version != 4
        or not address.is_link_local
        or port != 11434
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise IPhoneModelError("iphone_model_endpoint_not_allowed")
    return f"https://{address.compressed}:11434"


class _Completions:
    def __init__(self, client):
        self._client = client

    def create(
        self,
        *,
        model: str,
        messages: list[dict],
        temperature: float = 0.0,
        max_completion_tokens: int = 1024,
        max_tokens: int | None = None,
        **_ignored,
    ):
        if model != self._client.model:
            raise IPhoneModelError("iphone_model_name_mismatch")
        if not isinstance(messages, list) or not messages:
            raise IPhoneModelError("iphone_model_messages_invalid")
        token_limit = max_tokens if max_tokens is not None else max_completion_tokens
        if not isinstance(token_limit, int) or isinstance(token_limit, bool) or not 1 <= token_limit <= 8192:
            raise IPhoneModelError("iphone_model_token_limit_invalid")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool) or not 0 <= temperature <= 2:
            raise IPhoneModelError("iphone_model_temperature_invalid")

        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": float(temperature), "num_predict": token_limit},
        }
        try:
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError):
            raise IPhoneModelError("iphone_model_messages_invalid") from None
        req = request.Request(
            self._client.base_url + "/api/chat",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": "Bearer " + self._client.api_key,
            },
        )
        try:
            with self._client.opener.open(req, timeout=self._client.timeout) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except IPhoneModelError:
            raise
        except error.HTTPError as exc:
            raise IPhoneModelError(f"iphone_model_http_{exc.code}") from None
        except Exception as exc:
            # Never include exception text: urllib errors may contain request URLs.
            raise IPhoneModelError(f"iphone_model_request_{type(exc).__name__}") from None
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise IPhoneModelError("iphone_model_response_too_large")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise IPhoneModelError("iphone_model_response_invalid_json") from None
        try:
            content = data["message"]["content"]
        except (KeyError, TypeError):
            content = None
        if not isinstance(content, str) or not content.strip():
            raise IPhoneModelError("iphone_model_response_content_missing")
        return SimpleNamespace(
            choices=[SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason=data.get("done_reason") if isinstance(data, dict) else None,
            )]
        )


class _Chat:
    def __init__(self, client):
        self.completions = _Completions(client)


class IPhoneOnDeviceClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = IPHONE_ONDEVICE_URL,
        model: str = IPHONE_ONDEVICE_MODEL,
        timeout: float = 45.0,
        ca_bundle: str | None = None,
    ):
        self.base_url = _validate_endpoint(base_url)
        if not isinstance(api_key, str) or not api_key.strip():
            raise IPhoneModelError("iphone_model_api_key_missing")
        if model != IPHONE_ONDEVICE_MODEL:
            raise IPhoneModelError("iphone_model_name_not_allowed")
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 1 <= timeout <= 120:
            raise IPhoneModelError("iphone_model_timeout_invalid")
        try:
            context = ssl.create_default_context(cafile=ca_bundle or None)
            # The pinned self-signed certificate has no SAN. Keep CERT_REQUIRED
            # and CA validation, replacing only hostname matching with leaf pinning.
            context.check_hostname = False
            if context.verify_mode != ssl.CERT_REQUIRED:
                raise ssl.SSLError("certificate verification must remain required")
        except (OSError, ssl.SSLError):
            raise IPhoneModelError("iphone_model_ca_bundle_invalid") from None
        self.model = model
        self.api_key = api_key.strip()
        self.timeout = float(timeout)
        self.opener = request.build_opener(
            request.ProxyHandler({}),
            _redirect_blocker(),
            _PinnedHTTPSHandler(
                context=context,
                expected_fingerprint=IPHONE_ONDEVICE_CERT_SHA256,
            ),
        )
        self.chat = _Chat(self)


def create_iphone_model_client_from_env():
    api_key = os.environ.get("RSI_IPHONE_API_KEY", "")
    base_url = os.environ.get("RSI_IPHONE_BASE_URL", IPHONE_ONDEVICE_URL)
    ca_bundle = os.environ.get("RSI_IPHONE_CA_BUNDLE") or None
    model = os.environ.get("RSI_IPHONE_MODEL", IPHONE_ONDEVICE_MODEL)
    try:
        timeout = float(os.environ.get("RSI_IPHONE_TIMEOUT", "45"))
    except ValueError:
        raise IPhoneModelError("iphone_model_timeout_invalid") from None
    return IPhoneOnDeviceClient(
        api_key,
        base_url=base_url,
        model=model,
        timeout=timeout,
        ca_bundle=ca_bundle,
    )

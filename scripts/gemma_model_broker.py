"""Credential-free, request-bounded Unix-socket broker for the trusted local Gemma endpoint."""
from __future__ import annotations

import json
import os
import socket
import socketserver
import stat
import threading
import urllib.error
import urllib.request
from pathlib import Path

MODEL_ID = "gemma4-e2b"
UPSTREAM = "http://127.0.0.1:9379/v1/chat/completions"
MAX_REQUEST_BYTES = 1_500_000
MAX_RESPONSE_BYTES = 2_000_000
MAX_MESSAGE_CHARS = 600_000
MAX_MESSAGES = 2


class GemmaBrokerError(RuntimeError):
    """The local model broker could not be started safely."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _validate_payload(raw: bytes) -> bytes:
    if not raw or len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("request_size_invalid")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("request_json_invalid") from None
    if not isinstance(payload, dict) or payload.get("model") != MODEL_ID:
        raise ValueError("model_not_allowlisted")
    messages = payload.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise ValueError("messages_invalid")
    for item in messages:
        if (not isinstance(item, dict) or set(item) != {"role", "content"}
                or item.get("role") not in {"system", "user"}
                or not isinstance(item.get("content"), str)
                or not item["content"].strip()
                or len(item["content"]) > MAX_MESSAGE_CHARS):
            raise ValueError("message_not_allowlisted")
    if payload.get("stream") is not False:
        raise ValueError("streaming_not_allowed")
    temperature = payload.get("temperature")
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or temperature != 0:
        raise ValueError("temperature_not_allowed")
    limit = payload.get("max_tokens")
    if type(limit) is not int or not 1 <= limit <= 8192:
        raise ValueError("token_limit_invalid")
    if set(payload) - {"model", "messages", "temperature", "max_tokens", "stream", "response_format"}:
        raise ValueError("request_field_not_allowlisted")
    response_format = payload.get("response_format")
    if response_format is not None and response_format != {"type": "json_object"}:
        raise ValueError("response_format_not_allowlisted")
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _proxy(raw: bytes) -> tuple[int, bytes]:
    body = _validate_payload(raw)
    request = urllib.request.Request(
        UPSTREAM, data=body, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(request, timeout=240) as response:
            result = response.read(MAX_RESPONSE_BYTES + 1)
            status = response.status
    except urllib.error.HTTPError as exc:
        # Do not relay upstream error bodies, headers, or diagnostics.
        return 502, b'{"error":"local_model_upstream_rejected"}'
    except Exception:
        return 502, b'{"error":"local_model_upstream_unavailable"}'
    if len(result) > MAX_RESPONSE_BYTES:
        return 502, b'{"error":"local_model_response_too_large"}'
    try:
        decoded = json.loads(result.decode("utf-8"))
        content = decoded["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError):
        return 502, b'{"error":"local_model_response_invalid"}'
    return (200 if status == 200 else 502), result if status == 200 else b'{"error":"local_model_upstream_rejected"}'


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        try:
            request_line = self.rfile.readline(4097)
            if len(request_line) > 4096 or not request_line.endswith(b"\r\n"):
                self._reply(400, b'{"error":"request_line_invalid"}')
                return
            parts = request_line.decode("ascii").strip().split(" ")
            if len(parts) != 3 or parts[0] != "POST" or parts[1] != "/v1/chat/completions" or parts[2] != "HTTP/1.1":
                self._reply(404, b'{"error":"route_not_allowed"}')
                return
            headers = {}
            total = 0
            while True:
                line = self.rfile.readline(8193)
                total += len(line)
                if total > 16384 or not line.endswith(b"\r\n"):
                    self._reply(400, b'{"error":"headers_invalid"}')
                    return
                if line == b"\r\n":
                    break
                name, sep, value = line.partition(b":")
                if not sep:
                    self._reply(400, b'{"error":"headers_invalid"}')
                    return
                key = name.decode("ascii", "ignore").strip().lower()
                if key in headers:
                    self._reply(400, b'{"error":"duplicate_header"}')
                    return
                headers[key] = value.decode("latin1").strip()
            if headers.get("transfer-encoding") or headers.get("expect"):
                self._reply(400, b'{"error":"transfer_encoding_not_allowed"}')
                return
            if headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                self._reply(415, b'{"error":"content_type_invalid"}')
                return
            length = headers.get("content-length", "")
            if not length.isdigit() or int(length) < 1 or int(length) > MAX_REQUEST_BYTES:
                self._reply(413, b'{"error":"content_length_invalid"}')
                return
            raw = self.rfile.read(int(length))
            if len(raw) != int(length):
                self._reply(400, b'{"error":"body_incomplete"}')
                return
            try:
                status, response = _proxy(raw)
            except ValueError as exc:
                code = str(exc)
                safe = code if code.replace("_", "").isalnum() else "request_invalid"
                self._reply(400, json.dumps({"error": safe}).encode("ascii"))
                return
            self._reply(status, response)
        except (OSError, UnicodeError):
            return

    def _reply(self, status: int, body: bytes):
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 413: "Payload Too Large",
                  415: "Unsupported Media Type", 502: "Bad Gateway"}.get(status, "Error")
        try:
            self.wfile.write(
                f"HTTP/1.1 {status} {reason}\r\n".encode("ascii")
                + b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n".encode("ascii")
                + b"Connection: close\r\n\r\n" + body
            )
            self.wfile.flush()
        except OSError:
            pass


class GemmaModelBroker:
    """Own one private AF_UNIX listener and proxy only fixed Gemma chat requests."""

    def __init__(self, socket_path: str | Path):
        self.socket_path = Path(socket_path)
        self.server = None
        self.thread = None

    def start(self):
        path = self.socket_path
        if not path.is_absolute() or path.exists() or path.is_symlink():
            raise GemmaBrokerError("broker_socket_path_invalid")
        path.parent.mkdir(parents=True, exist_ok=True)
        class _Server(socketserver.ThreadingUnixStreamServer):
            daemon_threads = True
            allow_reuse_address = False
        try:
            self.server = _Server(str(path), _Handler)
            os.chmod(path, 0o600)
            if not stat.S_ISSOCK(path.lstat().st_mode):
                raise GemmaBrokerError("broker_socket_type_invalid")
            self.thread = threading.Thread(target=self.server.serve_forever, name="gemma-model-broker", daemon=True)
            self.thread.start()
            return self
        except Exception:
            self.close()
            raise GemmaBrokerError("broker_start_failed") from None

    def close(self):
        if self.server is not None:
            if self.thread is not None and self.thread.is_alive():
                self.server.shutdown()
            self.server.server_close()
            self.server = None
        if self.thread is not None:
            self.thread.join(timeout=2)
            self.thread = None
        try:
            if self.socket_path.is_socket():
                self.socket_path.unlink()
        except OSError:
            pass

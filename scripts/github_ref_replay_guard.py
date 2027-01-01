"""Persistent one-use nonce guard backed by an immutable Git reference.

Creating a uniquely named ref is atomic at GitHub: concurrent attempts for the
same repository/nonce cannot both succeed. A failed/ambiguous API operation
never grants freshness.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable


class GitHubReplayGuardError(RuntimeError):
    """The durable replay guard could not establish nonce freshness."""


_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_NONCE = re.compile(r"^[0-9a-f]{32}$")
_SHA40 = re.compile(r"^[0-9a-f]{40}$")


class GitHubRefReplayGuard:
    """Callable replay guard using create-ref as an atomic consume operation.

    The token needs Contents: write for the configured repository. The anchor
    commit is supplied by trusted runtime configuration, never by the envelope.
    Replay refs are intentionally immutable and must not be automatically pruned.
    """

    def __init__(
        self,
        *,
        token: str,
        repository: str,
        anchor_sha: str,
        opener: Callable = urllib.request.urlopen,
    ):
        if not isinstance(token, str) or not token.strip():
            raise ValueError("replay_guard_token_missing")
        if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository):
            raise ValueError("replay_guard_repository_invalid")
        if not isinstance(anchor_sha, str) or not _SHA40.fullmatch(anchor_sha):
            raise ValueError("replay_guard_anchor_sha_invalid")
        if not callable(opener):
            raise ValueError("replay_guard_opener_invalid")
        self.token = token
        self.repository = repository
        self.anchor_sha = anchor_sha
        self.opener = opener

    def _request(self, method: str, route: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        request = urllib.request.Request(
            "https://api.github.com" + route,
            data=body,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "trusted-receipt-replay-guard",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
            method=method,
        )
        try:
            with self.opener(request, timeout=15) as response:
                raw = response.read(65536)
            value = json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            raise exc
        except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError):
            raise GitHubReplayGuardError("replay_guard_api_unavailable_or_invalid") from None
        if not isinstance(value, dict):
            raise GitHubReplayGuardError("replay_guard_response_invalid")
        return value

    def __call__(self, repository: str, nonce: str) -> bool:
        if repository != self.repository:
            raise GitHubReplayGuardError("replay_guard_repository_mismatch")
        if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
            raise GitHubReplayGuardError("replay_guard_nonce_invalid")
        repo_path = urllib.parse.quote(self.repository, safe="/")
        ref_name = "refs/heads/orca-attestation-replay/" + nonce
        route = f"/repos/{repo_path}/git/refs"
        try:
            created = self._request("POST", route, {
                "ref": ref_name,
                "sha": self.anchor_sha,
            })
        except urllib.error.HTTPError as exc:
            if exc.code != 422:
                raise GitHubReplayGuardError("replay_guard_create_ref_failed") from None
            # 422 can mean an existing ref or another validation error. Confirm
            # the exact ref exists before classifying this nonce as consumed.
            encoded_ref = urllib.parse.quote(
                "heads/orca-attestation-replay/" + nonce, safe="/"
            )
            try:
                existing = self._request("GET", f"/repos/{repo_path}/git/ref/{encoded_ref}")
            except urllib.error.HTTPError as lookup_error:
                if lookup_error.code == 404:
                    raise GitHubReplayGuardError("replay_guard_ref_conflict_unconfirmed") from None
                raise GitHubReplayGuardError("replay_guard_lookup_failed") from None
            obj = existing.get("object")
            if not isinstance(obj, dict) or not isinstance(obj.get("sha"), str):
                raise GitHubReplayGuardError("replay_guard_existing_ref_invalid")
            return False
        obj = created.get("object")
        if not isinstance(obj, dict) or obj.get("sha") != self.anchor_sha:
            raise GitHubReplayGuardError("replay_guard_created_ref_unverified")
        return True

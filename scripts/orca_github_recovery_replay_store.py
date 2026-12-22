"""Durable GitHub Contents-API CAS store for Recovery retry replay state.

This module persists replay consumption only. A successful commit is not
execution authority; callers must keep Recovery execution separately disabled.
"""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable


class RecoveryCASStoreError(RuntimeError):
    """Persistence failed or could not be confirmed; callers must HOLD."""


class RecoveryCASConflict(RecoveryCASStoreError):
    """The replay-state blob changed since the caller loaded it."""


def validate_replay_state(state: Any) -> dict[str, Any]:
    expected = {"schema_version", "revision", "consumed_approval_ids", "consumed_nonces"}
    if not isinstance(state, dict) or set(state) != expected:
        raise RecoveryCASStoreError("recovery_state_fields_invalid")
    if type(state["schema_version"]) is not int or state["schema_version"] != 1:
        raise RecoveryCASStoreError("recovery_state_schema_invalid")
    if type(state["revision"]) is not int or state["revision"] < 0:
        raise RecoveryCASStoreError("recovery_state_revision_invalid")
    for field in ("consumed_approval_ids", "consumed_nonces"):
        values = state[field]
        if (not isinstance(values, list) or len(values) > 100000
                or any(not isinstance(item, str) or not item for item in values)
                or len(values) != len(set(values))):
            raise RecoveryCASStoreError("recovery_state_records_invalid")
    if len(state["consumed_approval_ids"]) != len(state["consumed_nonces"]):
        raise RecoveryCASStoreError("recovery_state_record_counts_mismatch")
    return state


class GitHubRecoveryReplayStateStore:
    """One-file CAS using GitHub's Contents API blob SHA as the CAS token.

    initialize() creates only the empty revision-zero state and never overwrites.
    load() returns the blob SHA and validated state. commit() uses that exact
    blob SHA in the Contents API PUT, then reads back and verifies the state.
    Any ambiguous response or failed read-back raises an error (HOLD).
    """

    EMPTY_STATE = {
        "schema_version": 1, "revision": 0,
        "consumed_approval_ids": [], "consumed_nonces": [],
    }

    def __init__(
        self, *, token: str, repository: str, branch: str = "orca-state",
        path: str = "state/recovery-retry-replay.json",
        opener: Callable = urllib.request.urlopen,
    ):
        if (not isinstance(token, str) or not token.strip()
                or not isinstance(repository, str) or repository.count("/") != 1
                or not isinstance(branch, str) or not branch
                or not isinstance(path, str) or not path or path.startswith("/")
                or ".." in path.split("/")):
            raise RecoveryCASStoreError("recovery_store_configuration_invalid")
        self.token, self.repository, self.branch, self.path = token, repository, branch, path
        self.opener = opener

    def _request(self, method: str, route: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(payload, sort_keys=True).encode()
        request = urllib.request.Request(
            "https://api.github.com" + route, data=body,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "recovery-replay-state-cas",
                **({"Content-Type": "application/json"} if body is not None else {}),
            }, method=method,
        )
        try:
            with self.opener(request, timeout=15) as response:
                value = json.loads(response.read(1_000_000).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if method == "GET" and exc.code == 404:
                raise RecoveryCASStoreError("recovery_state_not_found") from None
            if method == "PUT" and exc.code in (409, 422):
                raise RecoveryCASConflict("recovery_state_cas_conflict") from None
            raise RecoveryCASStoreError(f"github_contents_{method.lower()}_http_{exc.code}") from None
        except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError, OSError):
            raise RecoveryCASStoreError(f"github_contents_{method.lower()}_unavailable_or_invalid") from None
        if not isinstance(value, dict):
            raise RecoveryCASStoreError("github_contents_response_invalid")
        return value

    def _route(self, *, ref: str | None = None) -> str:
        repo = urllib.parse.quote(self.repository, safe="/")
        path = urllib.parse.quote(self.path, safe="/")
        suffix = "" if ref is None else "?ref=" + urllib.parse.quote(ref, safe="")
        return f"/repos/{repo}/contents/{path}{suffix}"

    def load(self) -> tuple[str, dict[str, Any]]:
        doc = self._request("GET", self._route(ref=self.branch))
        blob_sha = doc.get("sha")
        if not isinstance(blob_sha, str) or len(blob_sha) != 40:
            raise RecoveryCASStoreError("recovery_state_blob_sha_invalid")
        if doc.get("encoding") != "base64" or not isinstance(doc.get("content"), str):
            raise RecoveryCASStoreError("recovery_state_document_invalid")
        try:
            raw = base64.b64decode("".join(doc["content"].split()), validate=True)
            state = json.loads(raw.decode("utf-8"))
            validate_replay_state(state)
        except (ValueError, UnicodeError, json.JSONDecodeError):
            raise RecoveryCASStoreError("recovery_state_document_invalid") from None
        return blob_sha, state

    def initialize(self) -> tuple[str, dict[str, Any]]:
        """Create the empty replay ledger once; never overwrite an existing file."""
        try:
            return self.load()
        except RecoveryCASStoreError as exc:
            if str(exc) != "recovery_state_not_found":
                raise
        encoded = json.dumps(self.EMPTY_STATE, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        payload = {
            "message": "recovery: initialize retry replay ledger",
            "content": base64.b64encode(encoded.encode("utf-8")).decode("ascii"),
            "branch": self.branch,
        }
        self._request("PUT", self._route(), payload)
        blob, state = self.load()
        if state != self.EMPTY_STATE:
            raise RecoveryCASStoreError("recovery_state_initialization_readback_mismatch")
        return blob, state

    def commit(self, *, expected_blob_sha: str, new_state: dict[str, Any]) -> str:
        if not isinstance(expected_blob_sha, str) or len(expected_blob_sha) != 40:
            raise RecoveryCASStoreError("recovery_expected_blob_sha_invalid")
        validate_replay_state(new_state)
        current_blob, current_state = self.load()
        if current_blob != expected_blob_sha:
            raise RecoveryCASConflict("recovery_state_blob_changed")
        if new_state["revision"] != current_state["revision"] + 1:
            raise RecoveryCASStoreError("recovery_state_revision_not_sequential")
        old_approvals = current_state["consumed_approval_ids"]
        old_nonces = current_state["consumed_nonces"]
        new_approvals = new_state["consumed_approval_ids"]
        new_nonces = new_state["consumed_nonces"]
        if (new_approvals[:len(old_approvals)] != old_approvals
                or new_nonces[:len(old_nonces)] != old_nonces):
            raise RecoveryCASStoreError("recovery_state_records_not_append_only")
        if (len(new_approvals) != len(old_approvals) + 1
                or len(new_nonces) != len(old_nonces) + 1):
            raise RecoveryCASStoreError("recovery_state_must_append_exactly_one_pair")
        encoded = json.dumps(new_state, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        payload = {
            "message": f"recovery: consume retry approval revision {new_state['revision']}",
            "content": base64.b64encode(encoded.encode("utf-8")).decode("ascii"),
            "sha": expected_blob_sha,
            "branch": self.branch,
        }
        result = self._request("PUT", self._route(), payload)
        commit = result.get("commit")
        commit_sha = commit.get("sha") if isinstance(commit, dict) else None
        if not isinstance(commit_sha, str) or len(commit_sha) != 40:
            raise RecoveryCASStoreError("recovery_state_write_unconfirmed")
        actual_blob, actual_state = self.load()
        if actual_state != new_state or actual_blob == expected_blob_sha:
            raise RecoveryCASStoreError("recovery_state_readback_mismatch")
        return commit_sha

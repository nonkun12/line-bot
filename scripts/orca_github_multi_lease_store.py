"""GitHub-backed CAS persistence for the independent Orca multi-lease queue."""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from scripts.orca_multi_lease_queue import validate_state


class MultiLeaseStoreError(RuntimeError):
    """A multi-lease persistence operation failed closed."""


class MultiLeaseStateConflict(MultiLeaseStoreError):
    """The durable Git ref changed after the caller's snapshot."""


class GitHubMultiLeaseStateStore:
    """Persist the multi-lease schema independently of the legacy single-lease queue.

    commit() uses a non-force Git ref update whose commit parent is the exact
    expected ref SHA. A stale writer therefore cannot overwrite another claim.
    """

    def __init__(
        self, *, token: str, repository: str, branch: str = "orca-state",
        path: str = "state/multi-lease-queue.json",
        opener: Callable = urllib.request.urlopen,
    ):
        if (not isinstance(token, str) or not token.strip()
                or not isinstance(repository, str) or repository.count("/") != 1
                or not isinstance(branch, str) or not branch
                or not isinstance(path, str) or not path or path.startswith("/")
                or ".." in path.split("/")):
            raise MultiLeaseStoreError("store_configuration_invalid")
        self.token, self.repository, self.branch, self.path = token, repository, branch, path
        self.opener = opener

    def _request(self, method: str, route: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(payload, sort_keys=True).encode()
        path = urllib.parse.urlsplit(route).path
        operation = (
            "git_ref_read" if method == "GET" and path.endswith("/git/ref/heads/" + self.branch)
            else "contents_read" if method == "GET" and "/contents/" in path
            else "git_blob_create" if method == "POST" and path.endswith("/git/blobs")
            else "git_commit_read" if method == "GET" and "/git/commits/" in path
            else "git_tree_create" if method == "POST" and path.endswith("/git/trees")
            else "git_commit_create" if method == "POST" and path.endswith("/git/commits")
            else "git_ref_update" if method == "PATCH" and path.endswith("/git/refs/heads/" + self.branch)
            else "unknown"
        )
        request = urllib.request.Request(
            "https://api.github.com" + route, data=body,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "orca-github-multi-lease-cas",
                **({"Content-Type": "application/json"} if body is not None else {}),
            }, method=method,
        )
        try:
            with self.opener(request, timeout=15) as response:
                value = json.loads(response.read(1_000_000).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if method in ("PATCH", "PUT") and exc.code in (409, 422):
                raise MultiLeaseStateConflict("multi_lease_ref_conflict") from None
            # Preserve only bounded, non-secret GitHub diagnostics so permission
            # failures can be distinguished from policy/ruleset failures.
            detail = {}
            try:
                raw_error = exc.read(16_384).decode("utf-8", errors="replace")
                parsed = json.loads(raw_error)
                if isinstance(parsed, dict):
                    message = parsed.get("message")
                    if isinstance(message, str):
                        detail["message"] = message[:240]
                    doc = parsed.get("documentation_url")
                    if isinstance(doc, str) and doc.startswith("https://docs.github.com/"):
                        detail["documentation_url"] = doc[:300]
                    errors = parsed.get("errors")
                    if isinstance(errors, list):
                        safe_errors = []
                        for item in errors[:3]:
                            if isinstance(item, dict):
                                row = {k: item[k] for k in ("resource", "field", "code", "message")
                                       if isinstance(item.get(k), str)}
                                if row:
                                    safe_errors.append(row)
                        if safe_errors:
                            detail["errors"] = safe_errors
            except (UnicodeError, json.JSONDecodeError, OSError):
                pass
            suffix = ""
            # Capture GitHub's permission hint and request ID without exposing credentials.
            headers = exc.headers
            if headers is not None:
                accepted = headers.get("X-Accepted-GitHub-Permissions")
                if isinstance(accepted, str) and accepted:
                    detail["accepted_permissions"] = accepted[:240]
                request_id = headers.get("X-GitHub-Request-Id")
                if isinstance(request_id, str) and request_id:
                    detail["github_request_id"] = request_id[:120]
                resource = headers.get("X-OAuth-Scopes")
                if isinstance(resource, str) and resource:
                    detail["oauth_scopes"] = resource[:240]
            if detail:
                suffix = ":" + json.dumps(detail, sort_keys=True, separators=(",", ":"))
            raise MultiLeaseStoreError(
                f"github_api_{operation}_http_{exc.code}{suffix}"
            ) from None
        except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError):
            raise MultiLeaseStoreError(f"github_api_{operation}_unavailable_or_invalid") from None
        if not isinstance(value, dict):
            raise MultiLeaseStoreError("github_api_response_invalid")
        return value

    def _ref_route(self) -> str:
        repo = urllib.parse.quote(self.repository, safe="/")
        branch = urllib.parse.quote(self.branch, safe="")
        return f"/repos/{repo}/git/ref/heads/{branch}"

    def _ref_update_route(self) -> str:
        repo = urllib.parse.quote(self.repository, safe="/")
        branch = urllib.parse.quote(self.branch, safe="")
        return f"/repos/{repo}/git/refs/heads/{branch}"

    def _read_ref(self) -> str:
        obj = self._request("GET", self._ref_route()).get("object")
        sha = obj.get("sha") if isinstance(obj, dict) else None
        if not isinstance(sha, str) or len(sha) != 40:
            raise MultiLeaseStoreError("multi_lease_ref_sha_invalid")
        return sha

    def load(self) -> tuple[str, dict[str, Any]]:
        ref_sha = self._read_ref()
        repo = urllib.parse.quote(self.repository, safe="/")
        path = urllib.parse.quote(self.path, safe="/")
        doc = self._request("GET", f"/repos/{repo}/contents/{path}?ref={ref_sha}")
        if doc.get("encoding") != "base64" or not isinstance(doc.get("content"), str):
            raise MultiLeaseStoreError("multi_lease_document_invalid")
        try:
            raw = base64.b64decode("".join(doc["content"].split()), validate=True)
            state = json.loads(raw.decode("utf-8"))
            validate_state(state)
        except (ValueError, UnicodeError, json.JSONDecodeError):
            raise MultiLeaseStoreError("multi_lease_document_invalid") from None
        return ref_sha, state

    def snapshot(self) -> dict[str, Any]:
        """Return a validated point-in-time state for lease pre/postflight checks."""
        return self.load()[1]

    def commit(self, *, expected_ref_sha: str, new_state: dict[str, Any]) -> str:
        if not isinstance(expected_ref_sha, str) or len(expected_ref_sha) != 40:
            raise MultiLeaseStoreError("expected_ref_sha_invalid")
        try:
            validate_state(new_state)
        except Exception:
            raise MultiLeaseStoreError("multi_lease_state_invalid") from None
        current_ref, current_state = self.load()
        if current_ref != expected_ref_sha:
            raise MultiLeaseStateConflict("multi_lease_ref_changed")
        if new_state["revision"] != current_state["revision"] + 1:
            raise MultiLeaseStoreError("multi_lease_revision_not_sequential")

        # Build a commit whose sole parent is the exact snapshot the caller
        # loaded, then advance the branch with force=false. This is a real
        # Git-ref compare-and-swap: concurrent writers based on the same
        # parent cannot both advance the ref successfully.
        repo = urllib.parse.quote(self.repository, safe="/")
        encoded = json.dumps(
            new_state, ensure_ascii=False, sort_keys=True, indent=2,
        ) + "\\n"
        blob = self._request("POST", f"/repos/{repo}/git/blobs", {
            "content": encoded, "encoding": "utf-8",
        })
        blob_sha = blob.get("sha")
        if not isinstance(blob_sha, str) or len(blob_sha) != 40:
            raise MultiLeaseStoreError("multi_lease_blob_creation_failed")

        parent = self._request("GET", f"/repos/{repo}/git/commits/{expected_ref_sha}")
        tree_obj = parent.get("tree")
        base_tree = tree_obj.get("sha") if isinstance(tree_obj, dict) else None
        if not isinstance(base_tree, str) or len(base_tree) != 40:
            raise MultiLeaseStoreError("multi_lease_base_tree_invalid")
        tree = self._request("POST", f"/repos/{repo}/git/trees", {
            "base_tree": base_tree,
            "tree": [{
                "path": self.path, "mode": "100644", "type": "blob", "sha": blob_sha,
            }],
        })
        tree_sha = tree.get("sha")
        if not isinstance(tree_sha, str) or len(tree_sha) != 40:
            raise MultiLeaseStoreError("multi_lease_tree_creation_failed")
        commit = self._request("POST", f"/repos/{repo}/git/commits", {
            "message": f"orca: multi-lease queue revision {new_state['revision']}",
            "tree": tree_sha,
            "parents": [expected_ref_sha],
        })
        commit_sha = commit.get("sha")
        if not isinstance(commit_sha, str) or len(commit_sha) != 40:
            raise MultiLeaseStoreError("multi_lease_commit_creation_failed")

        updated = self._request("PATCH", self._ref_update_route(), {
            "sha": commit_sha, "force": False,
        })
        obj = updated.get("object")
        actual = obj.get("sha") if isinstance(obj, dict) else None
        if actual != commit_sha:
            raise MultiLeaseStoreError("multi_lease_ref_update_unconfirmed")
        return commit_sha

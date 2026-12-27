"""GitHub-native Orca queue persistence with optimistic SHA/CAS updates."""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from scripts.orca_queue_engine import validate_state


class QueueStoreError(RuntimeError):
    """A GitHub queue-state read or write failed closed."""


class QueueStateConflict(QueueStoreError):
    """The durable branch changed since the caller read it."""


def _github_http_error_category(exc: urllib.error.HTTPError) -> str:
    """Classify a GitHub rejection without exposing provider-controlled text."""
    try:
        payload = json.loads(exc.read(4096).decode("utf-8"))
    except (OSError, UnicodeError, ValueError):
        return "unclassified"
    message = payload.get("message", "") if isinstance(payload, dict) else ""
    if not isinstance(message, str):
        message = ""
    normalized = message.lower()
    if "resource not accessible by integration" in normalized:
        return "integration_permission"
    if "protected branch" in normalized or "branch protection" in normalized:
        return "branch_protection"
    if "ruleset" in normalized:
        return "ruleset"
    if "ref update failed" in normalized or "reference update failed" in normalized:
        return "ref_update_rejected"
    if "permission" in normalized or "write access" in normalized:
        return "write_permission"
    return "unclassified"


class GitHubQueueStateStore:
    def __init__(
        self, *, token: str, repository: str, branch: str = "orca-state",
        path: str = "state/queue.json", opener: Callable = urllib.request.urlopen,
    ):
        if (not isinstance(token, str) or not token.strip()
                or not isinstance(repository, str) or repository.count("/") != 1
                or not isinstance(branch, str) or not branch
                or not isinstance(path, str) or not path
                or path.startswith("/") or ".." in path.split("/")):
            raise QueueStoreError("store_configuration_invalid")
        self.token = token
        self.repository = repository
        self.branch = branch
        self.path = path
        self.opener = opener

    @staticmethod
    def _endpoint_label(route: str) -> str:
        if "/git/refs/" in route:
            return "git_ref_update"
        if "/git/ref/" in route:
            return "git_ref_read"
        if "/contents/" in route:
            return "contents"
        if route.endswith("/git/blobs"):
            return "git_blob_create"
        if "/git/commits/" in route:
            return "git_commit_read"
        if route.endswith("/git/trees"):
            return "git_tree_create"
        if route.endswith("/git/commits"):
            return "git_commit_create"
        return "other"

    def _request(self, method: str, route: str, payload: dict | None = None) -> dict:
        body = None if payload is None else json.dumps(payload, sort_keys=True).encode("utf-8")
        request = urllib.request.Request(
            "https://api.github.com" + route,
            data=body,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "orca-github-queue-cas",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
            method=method,
        )
        try:
            with self.opener(request, timeout=15) as response:
                raw = response.read(1_000_000)
            value = json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if method == "PATCH" and exc.code in (409, 422):
                raise QueueStateConflict("queue_state_ref_conflict") from None
            if exc.code == 404:
                if "/git/ref/" in route:
                    reason = "queue_state_branch_ref_not_found"
                elif "/contents/" in route:
                    reason = "queue_state_document_not_found"
                else:
                    reason = "github_api_resource_not_found"
                raise QueueStoreError(reason) from None
            # Preserve only an allowlisted category from GitHub's response.
            # Never expose response text, headers, tokens, or raw URLs.
            category = _github_http_error_category(exc) if exc.code == 403 else "not_applicable"
            reason = (
                f"github_api_http_status_{exc.code}_"
                f"{method.lower()}_{self._endpoint_label(route)}_{category}"
            )
            raise QueueStoreError(reason) from None
        except (urllib.error.URLError, TimeoutError, UnicodeError, json.JSONDecodeError):
            raise QueueStoreError("github_api_unavailable_or_invalid") from None
        if not isinstance(value, dict):
            raise QueueStoreError("github_api_response_invalid")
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
        response = self._request("GET", self._ref_route())
        obj = response.get("object")
        sha = obj.get("sha") if isinstance(obj, dict) else None
        if not isinstance(sha, str) or len(sha) != 40:
            raise QueueStoreError("queue_state_ref_sha_invalid")
        return sha

    def load(self) -> tuple[str, dict[str, Any]]:
        ref_sha = self._read_ref()
        repo = urllib.parse.quote(self.repository, safe="/")
        path = urllib.parse.quote(self.path, safe="/")
        document = self._request(
            "GET", f"/repos/{repo}/contents/{path}?ref={ref_sha}",
        )
        if document.get("encoding") != "base64" or not isinstance(document.get("content"), str):
            raise QueueStoreError("queue_state_document_invalid")
        try:
            raw = base64.b64decode("".join(document["content"].split()), validate=True)
            state = json.loads(raw.decode("utf-8"))
            validate_state(state)
        except (ValueError, UnicodeError, json.JSONDecodeError):
            raise QueueStoreError("queue_state_document_invalid") from None
        return ref_sha, state

    def commit(self, *, expected_ref_sha: str, new_state: dict[str, Any]) -> str:
        if not isinstance(expected_ref_sha, str) or len(expected_ref_sha) != 40:
            raise QueueStoreError("expected_ref_sha_invalid")
        validate_state(new_state)
        current_ref, current_state = self.load()
        if current_ref != expected_ref_sha:
            raise QueueStateConflict("queue_state_ref_changed")
        if new_state["revision"] != current_state["revision"] + 1:
            raise QueueStoreError("queue_state_revision_not_sequential")

        repo = urllib.parse.quote(self.repository, safe="/")
        encoded = json.dumps(
            new_state, ensure_ascii=False, sort_keys=True, indent=2,
        ) + "\n"
        blob = self._request("POST", f"/repos/{repo}/git/blobs", {
            "content": encoded, "encoding": "utf-8",
        })
        blob_sha = blob.get("sha")
        if not isinstance(blob_sha, str) or len(blob_sha) != 40:
            raise QueueStoreError("queue_state_blob_creation_failed")

        parent = self._request("GET", f"/repos/{repo}/git/commits/{expected_ref_sha}")
        tree_obj = parent.get("tree")
        base_tree = tree_obj.get("sha") if isinstance(tree_obj, dict) else None
        if not isinstance(base_tree, str) or len(base_tree) != 40:
            raise QueueStoreError("queue_state_base_tree_invalid")
        tree = self._request("POST", f"/repos/{repo}/git/trees", {
            "base_tree": base_tree,
            "tree": [{
                "path": self.path, "mode": "100644", "type": "blob", "sha": blob_sha,
            }],
        })
        tree_sha = tree.get("sha")
        if not isinstance(tree_sha, str) or len(tree_sha) != 40:
            raise QueueStoreError("queue_state_tree_creation_failed")
        commit = self._request("POST", f"/repos/{repo}/git/commits", {
            "message": f"orca: update queue state revision {new_state['revision']}",
            "tree": tree_sha,
            "parents": [expected_ref_sha],
        })
        commit_sha = commit.get("sha")
        if not isinstance(commit_sha, str) or len(commit_sha) != 40:
            raise QueueStoreError("queue_state_commit_creation_failed")

        updated = self._request("PATCH", self._ref_update_route(), {
            "sha": commit_sha, "force": False,
        })
        obj = updated.get("object")
        actual = obj.get("sha") if isinstance(obj, dict) else None
        if actual != commit_sha:
            raise QueueStoreError("queue_state_ref_update_unconfirmed")
        return commit_sha

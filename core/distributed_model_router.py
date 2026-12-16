"""Explicit task routing between Mac Qwen3:14B and iPhone Qwen3-4B.

This is a routing primitive only. It does not start either model, change local
configuration, dispatch hosted jobs, or fall back between devices.
"""
from __future__ import annotations

from core.iphone_model_client import IPhoneModelError


IPHONE_TASKS = frozenset({"summarize", "classify", "extract_facts", "draft_test_cases"})
MAC_TASKS = frozenset({"code_generation", "code_review", "architecture", "final_decision"})


class ModelRouteError(RuntimeError):
    """Safe routing error that never includes credentials or prompt contents."""


class DistributedModelRouter:
    """Route explicit tasks; optional iPhone work never blocks required Mac work."""

    def __init__(self, *, mac_client, iphone_client=None):
        if mac_client is None:
            raise ModelRouteError("mac_model_client_required")
        self._mac_client = mac_client
        self._iphone_client = iphone_client

    @staticmethod
    def target_for(task_kind: str) -> str:
        if not isinstance(task_kind, str):
            raise ModelRouteError("task_kind_invalid")
        if task_kind in IPHONE_TASKS:
            return "iphone"
        if task_kind in MAC_TASKS:
            return "mac"
        raise ModelRouteError("task_kind_not_allowlisted")

    def complete(
        self,
        *,
        task_kind: str,
        messages: list[dict],
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ):
        target = self.target_for(task_kind)
        if not isinstance(messages, list) or not messages:
            raise ModelRouteError("messages_invalid")
        if target == "iphone":
            if self._iphone_client is None:
                raise ModelRouteError("iphone_model_unavailable")
            client = self._iphone_client
        else:
            client = self._mac_client

        return client.chat.completions.create(
            model=client.model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )

    def complete_optional(
        self,
        *,
        task_kind: str,
        messages: list[dict],
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ):
        """Run optional iPhone work when reachable; return None if unavailable.

        Required Mac tasks still execute normally. iPhone failures are skipped,
        never retried on Mac, and never prevent the caller's main Loop task.
        """
        target = self.target_for(task_kind)
        if target == "mac":
            return self.complete(
                task_kind=task_kind,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        if not isinstance(messages, list) or not messages:
            raise ModelRouteError("messages_invalid")
        if self._iphone_client is None:
            return None
        try:
            return self.complete(
                task_kind=task_kind,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        except IPhoneModelError:
            return None

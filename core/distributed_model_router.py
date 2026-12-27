"""Retired distributed model router compatibility surface.

The former Mac/iPhone routing implementation is intentionally disabled.
Public call signatures remain available so legacy callers fail closed with a
stable error instead of an unexpected Python argument-binding TypeError.
"""

IPHONE_TASKS = frozenset()
MAC_TASKS = frozenset()


class ModelRouteError(RuntimeError):
    """Safe error raised when a retired model route is invoked."""


class DistributedModelRouter:
    def __init__(self, *, mac_client, iphone_client=None):
        raise ModelRouteError("distributed_model_router_retired")

    @staticmethod
    def target_for(task_kind: str) -> str:
        raise ModelRouteError("distributed_model_router_retired")

    def complete(
        self,
        *,
        task_kind: str,
        messages: list[dict],
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ):
        raise ModelRouteError("distributed_model_router_retired")

    def complete_optional(
        self,
        *,
        task_kind: str,
        messages: list[dict],
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ):
        raise ModelRouteError("distributed_model_router_retired")

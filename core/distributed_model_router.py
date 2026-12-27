"""Retired distributed model router compatibility surface."""

IPHONE_TASKS = frozenset()
MAC_TASKS = frozenset()


class ModelRouteError(RuntimeError):
    """Safe error raised when a retired model route is invoked."""


class DistributedModelRouter:
    def __init__(self, *_args, **_kwargs):
        raise ModelRouteError("distributed_model_router_retired")

    @staticmethod
    def target_for(_task_kind):
        raise ModelRouteError("distributed_model_router_retired")

    def complete(self, **_kwargs):
        raise ModelRouteError("distributed_model_router_retired")

    def complete_optional(self, **_kwargs):
        raise ModelRouteError("distributed_model_router_retired")

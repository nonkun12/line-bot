import pytest

from core.distributed_model_router import DistributedModelRouter, ModelRouteError


def test_retired_distributed_router_fails_closed():
    with pytest.raises(ModelRouteError, match="router_retired"):
        DistributedModelRouter(mac_client=object())


def test_retired_router_has_no_allowlisted_routes():
    from core.distributed_model_router import IPHONE_TASKS, MAC_TASKS

    assert IPHONE_TASKS == frozenset()
    assert MAC_TASKS == frozenset()

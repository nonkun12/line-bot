import pytest

from core.iphone_model_client import (
    IPhoneModelError,
    IPhoneOnDeviceClient,
    create_iphone_model_client_from_env,
)


def test_retired_iphone_client_fails_closed():
    with pytest.raises(IPhoneModelError, match="adapter_retired"):
        IPhoneOnDeviceClient("unused")


def test_retired_iphone_client_factory_fails_closed():
    with pytest.raises(IPhoneModelError, match="adapter_retired"):
        create_iphone_model_client_from_env()

"""Retired iPhone model adapter compatibility surface.

The on-device model execution path is retired. This module remains only so
legacy imports fail closed with a stable, non-secret-bearing error.
"""

IPHONE_ONDEVICE_URL = ""
IPHONE_ONDEVICE_MODEL = ""


class IPhoneModelError(RuntimeError):
    """Safe error raised when a retired iPhone model adapter is invoked."""


class IPhoneOnDeviceClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = IPHONE_ONDEVICE_URL,
        model: str = IPHONE_ONDEVICE_MODEL,
        timeout: float = 45.0,
        ca_bundle: str | None = None,
    ):
        raise IPhoneModelError("iphone_model_adapter_retired")


def create_iphone_model_client_from_env():
    raise IPhoneModelError("iphone_model_adapter_retired")

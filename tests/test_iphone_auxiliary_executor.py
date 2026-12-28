import pytest

from core.iphone_auxiliary_executor import IPhoneAuxiliaryExecutor


def test_retired_iphone_auxiliary_executor_fails_closed():
    with pytest.raises(RuntimeError, match="executor_retired"):
        IPhoneAuxiliaryExecutor(router=object())

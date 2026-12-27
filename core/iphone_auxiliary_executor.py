"""Retired iPhone auxiliary executor compatibility surface."""

class IPhoneAuxiliaryExecutor:
    def __init__(self, *_args, **_kwargs):
        raise RuntimeError("iphone_auxiliary_executor_retired")

    def execute(self, _task):
        raise RuntimeError("iphone_auxiliary_executor_retired")

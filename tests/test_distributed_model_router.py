from types import SimpleNamespace

import pytest

from core.distributed_model_router import DistributedModelRouter, ModelRouteError
from core.iphone_model_client import IPhoneModelError


class FakeClient:
    def __init__(self, model, content):
        self.model = model
        self.content = content
        self.calls = []
        self.error = None

        def create(**kwargs):
            self.calls.append(kwargs)
            if self.error:
                raise self.error
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))]
            )

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


def test_small_independent_tasks_route_to_iphone():
    mac = FakeClient("qwen3:14b", "mac")
    iphone = FakeClient("qwen3-4b", "iphone")
    router = DistributedModelRouter(mac_client=mac, iphone_client=iphone)

    result = router.complete(
        task_kind="summarize",
        messages=[{"role": "user", "content": "summarize"}],
        max_tokens=128,
    )

    assert result.choices[0].message.content == "iphone"
    assert len(iphone.calls) == 1
    assert mac.calls == []
    assert iphone.calls[0]["model"] == "qwen3-4b"
    assert iphone.calls[0]["max_tokens"] == 128


def test_code_and_final_decision_route_to_mac():
    mac = FakeClient("qwen3:14b", "mac")
    iphone = FakeClient("qwen3-4b", "iphone")
    router = DistributedModelRouter(mac_client=mac, iphone_client=iphone)

    for task in ("code_generation", "code_review", "architecture", "final_decision"):
        router.complete(task_kind=task, messages=[{"role": "user", "content": "work"}])

    assert len(mac.calls) == 4
    assert iphone.calls == []


def test_strict_iphone_route_fails_closed_without_mac_fallback():
    mac = FakeClient("qwen3:14b", "mac")
    router = DistributedModelRouter(mac_client=mac)

    with pytest.raises(ModelRouteError, match="iphone_model_unavailable"):
        router.complete(
            task_kind="summarize",
            messages=[{"role": "user", "content": "summarize"}],
        )

    assert mac.calls == []


def test_optional_iphone_task_is_skipped_when_not_connected():
    mac = FakeClient("qwen3:14b", "mac")
    router = DistributedModelRouter(mac_client=mac)

    result = router.complete_optional(
        task_kind="summarize",
        messages=[{"role": "user", "content": "summarize"}],
    )

    assert result is None
    assert mac.calls == []


def test_optional_iphone_transport_error_is_skipped_without_mac_fallback():
    mac = FakeClient("qwen3:14b", "mac")
    iphone = FakeClient("qwen3-4b", "iphone")
    iphone.error = IPhoneModelError("iphone_model_request_timeout")
    router = DistributedModelRouter(mac_client=mac, iphone_client=iphone)

    result = router.complete_optional(
        task_kind="extract_facts",
        messages=[{"role": "user", "content": "extract"}],
    )

    assert result is None
    assert len(iphone.calls) == 1
    assert mac.calls == []


def test_optional_mac_task_remains_required():
    mac = FakeClient("qwen3:14b", "mac")
    router = DistributedModelRouter(mac_client=mac)

    result = router.complete_optional(
        task_kind="final_decision",
        messages=[{"role": "user", "content": "decide"}],
    )

    assert result.choices[0].message.content == "mac"
    assert len(mac.calls) == 1


def test_unknown_task_kind_fails_closed():
    mac = FakeClient("qwen3:14b", "mac")
    iphone = FakeClient("qwen3-4b", "iphone")
    router = DistributedModelRouter(mac_client=mac, iphone_client=iphone)

    with pytest.raises(ModelRouteError, match="task_kind_not_allowlisted"):
        router.complete(task_kind="arbitrary", messages=[{"role": "user", "content": "x"}])

    assert mac.calls == []
    assert iphone.calls == []


def test_missing_mac_client_is_rejected():
    with pytest.raises(ModelRouteError, match="mac_model_client_required"):
        DistributedModelRouter(mac_client=None)


def test_empty_messages_are_rejected_before_dispatch():
    mac = FakeClient("qwen3:14b", "mac")
    iphone = FakeClient("qwen3-4b", "iphone")
    router = DistributedModelRouter(mac_client=mac, iphone_client=iphone)

    with pytest.raises(ModelRouteError, match="messages_invalid"):
        router.complete(task_kind="summarize", messages=[])

    assert mac.calls == []
    assert iphone.calls == []

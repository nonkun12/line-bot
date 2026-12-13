from types import SimpleNamespace

import pytest

from core.distributed_model_router import DistributedModelRouter
from core.iphone_auxiliary_executor import IPhoneAuxiliaryExecutor
from core.iphone_model_client import IPhoneModelError
from core.multi_agent import AgentResult, AgentRole, AgentTask


class FakeClient:
    def __init__(self, model, content="iphone result", error=None):
        self.model = model
        self.content = content
        self.error = error
        self.calls = []

        def create(**kwargs):
            self.calls.append(kwargs)
            if self.error:
                raise self.error
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=self.content))]
            )

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))


def make_task(*, role=AgentRole.IPHONE_AUXILIARY, resources=frozenset({"model-task:summarize"})):
    return AgentTask(
        task_id="aux-summary",
        role=role,
        instruction="Summarize these independent facts.",
        resources=resources,
    )


def test_connected_iphone_executes_explicit_auxiliary_task():
    mac = FakeClient("qwen3:14b", "must not run")
    iphone = FakeClient("qwen3-4b", "short summary")
    executor = IPhoneAuxiliaryExecutor(
        DistributedModelRouter(mac_client=mac, iphone_client=iphone)
    )

    result = executor.execute(make_task())

    assert result == AgentResult("aux-summary", True, "short summary")
    assert len(iphone.calls) == 1
    assert iphone.calls[0]["model"] == "qwen3-4b"
    assert mac.calls == []


def test_disconnected_iphone_skips_auxiliary_task_without_mac_fallback():
    mac = FakeClient("qwen3:14b", "must not run")
    executor = IPhoneAuxiliaryExecutor(DistributedModelRouter(mac_client=mac))

    result = executor.execute(make_task())

    assert result == AgentResult("aux-summary", True, "optional_iphone_skipped")
    assert mac.calls == []


def test_iphone_transport_failure_skips_without_mac_fallback():
    mac = FakeClient("qwen3:14b", "must not run")
    iphone = FakeClient("qwen3-4b", error=IPhoneModelError("iphone_model_request_timeout"))
    executor = IPhoneAuxiliaryExecutor(
        DistributedModelRouter(mac_client=mac, iphone_client=iphone)
    )

    result = executor.execute(make_task())

    assert result == AgentResult("aux-summary", True, "optional_iphone_skipped")
    assert len(iphone.calls) == 1
    assert mac.calls == []


def test_non_auxiliary_role_is_rejected():
    executor = IPhoneAuxiliaryExecutor(
        DistributedModelRouter(mac_client=FakeClient("qwen3:14b"))
    )

    with pytest.raises(ValueError, match="iphone_auxiliary_role_required"):
        executor.execute(make_task(role=AgentRole.TESTER))


@pytest.mark.parametrize(
    "resources",
    [
        frozenset(),
        frozenset({"model-task:unknown"}),
        frozenset({"model-task:summarize", "model-task:classify"}),
    ],
)
def test_task_requires_exactly_one_allowlisted_iphone_task_marker(resources):
    executor = IPhoneAuxiliaryExecutor(
        DistributedModelRouter(mac_client=FakeClient("qwen3:14b"))
    )

    with pytest.raises(ValueError, match="one_allowlisted_iphone_task_resource_required"):
        executor.execute(make_task(resources=resources))


def test_auxiliary_executor_does_not_accept_mac_only_task_kind():
    executor = IPhoneAuxiliaryExecutor(
        DistributedModelRouter(mac_client=FakeClient("qwen3:14b"))
    )
    task = make_task(resources=frozenset({"model-task:code_review"}))

    with pytest.raises(ValueError, match="one_allowlisted_iphone_task_resource_required"):
        executor.execute(task)


def test_distributed_runtime_continues_required_mac_work_when_iphone_is_absent():
    from core.distributed_runtime import DistributedDevelopmentCoordinator

    class MacExecutor:
        def __init__(self):
            self.calls = []

        def execute(self, task):
            self.calls.append(task.task_id)
            return AgentResult(task.task_id, True, "required Mac task completed")

    mac_model = FakeClient("qwen3:14b")
    mac_executor = MacExecutor()
    iphone_executor = IPhoneAuxiliaryExecutor(
        DistributedModelRouter(mac_client=mac_model)
    )
    coordinator = DistributedDevelopmentCoordinator(
        {
            AgentRole.MANAGER: mac_executor,
            AgentRole.IPHONE_AUXILIARY: iphone_executor,
        }
    )

    report = coordinator.run(
        (
            AgentTask(
                task_id="optional-summary",
                role=AgentRole.IPHONE_AUXILIARY,
                instruction="Summarize context.",
                resources=frozenset({"model-task:summarize"}),
            ),
            AgentTask(
                task_id="required-decision",
                role=AgentRole.MANAGER,
                instruction="Make the required decision.",
                depends_on=("optional-summary",),
            ),
        )
    ).report

    assert report.success
    assert report.integration_ready
    assert mac_executor.calls == ["required-decision"]
    assert mac_model.calls == []
    assert [item.result.summary for item in report.completed] == [
        "optional_iphone_skipped",
        "required Mac task completed",
    ]

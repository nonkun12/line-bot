"""Public English-learning agent exports.

The package-level ``agent`` keeps the historical ``english`` contract.
The richer follow-up implementation remains available from
``agents.english.node``, but is imported lazily so lightweight modules
(e.g. the deterministic core-image dictionary) do not load runtime services.
"""

from typing import Any

from agents.english_agent import EnglishLearningAgent, agent, build_english_responder

__all__ = ["EnglishLearningAgent", "agent", "build_english_responder", "english_learning_agent_node"]


def __dir__() -> list[str]:
    return sorted(__all__)


def __getattr__(name: str) -> Any:
    if name == "english_learning_agent_node":
        from .node import english_learning_agent_node

        return english_learning_agent_node
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

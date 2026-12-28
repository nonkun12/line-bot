"""Regression tests for lightweight English package imports."""

import subprocess
import sys
from pathlib import Path


def _run_isolated(code: str) -> None:
    repo_root = Path(__file__).resolve().parents[3]
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        check=True,
        capture_output=True,
        text=True,
    )


def test_core_image_import_does_not_load_runtime_dependencies():
    _run_isolated(
        """
import sys
import agents.english.core_image
assert 'agents.english.node' not in sys.modules
assert 'ai_client' not in sys.modules
assert 'config' not in sys.modules
"""
    )


def test_lazy_node_export_remains_importable():
    _run_isolated(
        """
from agents.english import english_learning_agent_node
assert callable(english_learning_agent_node)
assert english_learning_agent_node.__module__ == 'agents.english.node'
"""
    )


def test_all_declared_exports_are_accessible_and_listed_by_dir():
    _run_isolated(
        """
import agents.english as english
assert all(getattr(english, name) is not None for name in english.__all__)
assert set(english.__all__).issubset(set(dir(english)))
"""
    )


def test_unknown_package_attribute_raises_attribute_error():
    _run_isolated(
        """
import agents.english as english
try:
    english.nonexistent_attribute
except AttributeError as exc:
    assert "has no attribute 'nonexistent_attribute'" in str(exc)
else:
    raise AssertionError('unknown attribute unexpectedly resolved')
"""
    )

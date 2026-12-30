"""Keep state-only Recovery AI tools importable without optional graph dependencies."""

import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_r1_state_utility_import_does_not_require_langgraph():
    probe = r"""
import importlib.abc
import sys

class BlockLangGraph(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "langgraph" or fullname.startswith("langgraph."):
            raise ModuleNotFoundError("langgraph intentionally unavailable")

sys.meta_path.insert(0, BlockLangGraph())
from scripts.clear_approved_r1_hold import TASK_ID
assert TASK_ID == "agent-events-empty-payload-immutable-20261230-r1"
"""
    result = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr

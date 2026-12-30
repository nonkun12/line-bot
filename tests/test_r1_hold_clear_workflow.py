"""Regression checks for the narrowly scoped r1 durable HOLD-clear workflow.

Before PR #2636 lands, main does not yet contain the implementation files.
The skip condition is false on the implementation branch, so both checks run there.
"""

import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/recovery-ai-r1-approved-hold-clear.yml"
SCRIPT = ROOT / "scripts/clear_approved_r1_hold.py"

pytestmark = pytest.mark.skipif(
    not WORKFLOW.is_file() or not SCRIPT.is_file(),
    reason="r1 HOLD-clear implementation is introduced by PR #2636",
)


def test_state_cas_conflict_refetches_and_reapplies_r1_delta():
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "for attempt in 1 2 3; do" in workflow
    assert 'gh api "${state_api}?ref=autonomous-loop-state" > "${response}"' in workflow
    assert "blob_sha=\"$(jq -r '.sha' \"${response}\")\"" in workflow
    assert 'python -m scripts.clear_approved_r1_hold --durable-state "${state_file}"' in workflow
    assert '--arg sha "${blob_sha}"' in workflow
    assert 'base64 -w0 "${state_file}" > "${encoded_file}"' in workflow
    assert "--rawfile content" in workflow
    assert 'gh api --method PUT "${state_api}" --input "${payload_file}"' in workflow
    assert '--arg sha "${blob_sha}"' in workflow
    assert "CAS conflict or transient API failure" in workflow
    assert 'if [ "${updated}" -ne 1 ]; then' in workflow
    assert "exit 1" in workflow


def test_push_trigger_is_r1_scoped_and_one_shot():
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "push:" in workflow
    assert "branches: [main]" in workflow
    assert ".github/workflows/recovery-ai-r1-approved-hold-clear.yml" in workflow
    assert "r1-hold-clear-once" in workflow
    assert 'record.get("held") is not True' in workflow
    assert 'record.get("hold_clear_approval") is not None' in workflow
    assert "python -m scripts.clear_approved_r1_hold" in workflow


def test_durable_state_writer_emits_one_real_trailing_newline():
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    writes = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "write"
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
    ]
    assert any(node.args[0].value == "\n" for node in writes)
    assert not any(node.args[0].value == "\\n" for node in writes)

"""Regression checks for the narrowly scoped r1 durable HOLD-clear workflow."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_state_cas_conflict_refetches_and_reapplies_r1_delta():
    workflow = (
        ROOT / ".github/workflows/recovery-ai-r1-approved-hold-clear.yml"
    ).read_text(encoding="utf-8")

    # Every retry must fetch the latest blob and derive the PUT's expected SHA
    # from that same response, rather than retrying a stale state snapshot.
    assert "for attempt in 1 2 3; do" in workflow
    assert 'gh api "${state_api}?ref=autonomous-loop-state" > "${response}"' in workflow
    assert "blob_sha=\"$(jq -r '.sha' \"${response}\")\"" in workflow
    assert 'python -m scripts.clear_approved_r1_hold --durable-state "${state_file}"' in workflow
    assert '--arg sha "${blob_sha}"' in workflow
    assert 'gh api --method PUT "${state_api}" --input -' in workflow
    assert "CAS conflict or transient API failure" in workflow
    assert 'if [ "${updated}" -ne 1 ]; then' in workflow
    assert "exit 1" in workflow


def test_durable_state_writer_emits_one_real_trailing_newline():
    source = (
        ROOT / "scripts/clear_approved_r1_hold.py"
    ).read_text(encoding="utf-8")
    tree = ast.parse(source)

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

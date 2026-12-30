import json

import pytest

from scripts.known_success_task_health_check import validate_known_success_task, KNOWN_TASK_ID


def _write_fixture(tmp_path, allowed_paths=None, test_source=None):
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({"tasks": [{
        "id": KNOWN_TASK_ID,
        "instruction": "ObsidianVault.search_notes skips invalid UTF-8 and returns z-valid.md",
        "allowed_paths": allowed_paths or ["tests/test_obsidian.py"],
    }]}), encoding="utf-8")
    test_file = tmp_path / "test_obsidian.py"
    test_file.write_text(test_source or "def test_search_notes_skips_invalid_utf8_boundary(tmp_path):\n    write_bytes()\n    write_text()\n    search_notes('z-valid.md')\n", encoding="utf-8")
    return catalog, test_file


def test_known_success_health_check_pins_catalog_boundary_and_regression_test(tmp_path):
    catalog, test_file = _write_fixture(tmp_path)
    assert validate_known_success_task(catalog, test_file) == (
        "tests/test_obsidian.py::test_search_notes_skips_invalid_utf8_boundary"
    )


def test_known_success_health_check_fails_closed_on_path_or_test_drift(tmp_path):
    catalog, test_file = _write_fixture(tmp_path, allowed_paths=["core/obsidian.py"])
    with pytest.raises(ValueError, match="path boundary"):
        validate_known_success_task(catalog, test_file)
    catalog, test_file = _write_fixture(tmp_path, test_source="def unrelated_test():\n    pass\n")
    with pytest.raises(ValueError, match="regression test"):
        validate_known_success_task(catalog, test_file)

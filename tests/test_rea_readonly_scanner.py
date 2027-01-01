"""Regression tests for the isolated read-only REA scanner."""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.rea_readonly_scanner import ScanBlocked, scan_commit_diff, scan_repository


class ReadonlyScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(
            ["git", "config", "user.email", "rea-tests@example.invalid"],
            cwd=self.root, check=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "REA tests"],
            cwd=self.root, check=True,
        )
        self._write("scripts/good.py", "VALUE = 1\n")
        self._write("tests/valid.json", '{"ok": true}\n')
        self._write(
            ".github/workflows/safe.yml",
            "env:\n  AUTO_APPLY_PATCH: \"false\"\n  AUTO_DEPLOY: \"false\"\n",
        )
        self._commit()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write(self, relative: str, content: str) -> None:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def _commit(self) -> None:
        subprocess.run(["git", "add", "--all"], cwd=self.root, check=True)
        subprocess.run(
            ["git", "commit", "-qm", "fixture"],
            cwd=self.root, check=True,
        )

    def test_clean_scan_is_repeatable_and_read_only(self) -> None:
        before = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=self.root, text=True
        )
        first = scan_repository(self.root)
        second = scan_repository(self.root)
        after = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=self.root, text=True
        )
        self.assertEqual(first, second)
        self.assertEqual(first["status"], "PASS")
        self.assertTrue(first["capabilities"]["read_only"])
        self.assertFalse(first["capabilities"]["executes_project_code"])
        self.assertFalse(first["capabilities"]["patches_tasks_hold_merge_deploy"])
        self.assertEqual(before, after)

    def test_reports_syntax_and_enabled_safety_flag_without_source_text(self) -> None:
        self._write("scripts/bad.py", "def broken(:\n  TOKEN = 'do-not-print-this-secret'\n")
        self._write(
            ".github/workflows/unsafe.yml",
            "env:\n  AUTO_DEPLOY: true\n",
        )
        self._commit()

        report = scan_repository(self.root)
        rendered = json.dumps(report, sort_keys=True)
        categories = {item["category"] for item in report["findings"]}
        self.assertEqual(report["status"], "FINDINGS")
        self.assertIn("python_syntax", categories)
        self.assertIn("safety_flag", categories)
        self.assertNotIn("do-not-print-this-secret", rendered)
        self.assertNotIn("broken(:", rendered)

    def test_repository_scan_checks_valid_and_invalid_javascript_syntax(self) -> None:
        if shutil.which("node") is None:
            self.skipTest("Node.js is required for JavaScript syntax validation")
        oracle = '''"use strict";

let input = "";
process.stdin.setEncoding("utf8");
process.stdin.on("data", chunk => { input += chunk; });
process.stdin.on("end", () => {
  const value = JSON.parse(input);
  if (value === null || Array.isArray(value) || typeof value !== "object") {
    throw new Error("object_required");
  }
  const keys = Object.keys(value).sort();
  const sorted = {};
  for (const key of keys) {
    const item = value[key];
    if (typeof item === "string") {
      if (!/^[\\x00-\\x7f]*$/.test(item)) throw new Error("ascii_only");
    } else if (!Number.isSafeInteger(item)) {
      throw new Error("safe_integer_or_ascii_string_required");
    }
    sorted[key] = item;
  }
  process.stdout.write(JSON.stringify(sorted));
});
'''
        self._write("tests/jcs_interop_oracle.js", oracle)
        self._commit()
        valid = scan_repository(self.root)
        self.assertEqual(valid["status"], "PASS")

        self._write("tests/invalid_repository.js", "function broken( {\\n")
        self._commit()
        invalid = scan_repository(self.root)
        self.assertEqual(invalid["status"], "FINDINGS")
        finding = next(
            item for item in invalid["findings"]
            if item["category"] == "javascript_syntax"
        )
        self.assertEqual(finding["evidence"]["path"], "tests/invalid_repository.js")
        self.assertEqual(finding["severity"], "HIGH")

    def test_repository_javascript_scan_fails_closed_when_node_is_unavailable(self) -> None:
        self._write("tests/valid_repository.js", "const answer = 42;\\n")
        self._commit()
        with patch("scripts.rea_readonly_scanner.shutil.which", return_value=None):
            with self.assertRaisesRegex(ScanBlocked, "javascript_parser_unavailable"):
                scan_repository(self.root)

    def test_commit_diff_scans_generated_output_and_binds_hashes(self) -> None:
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        self._write("scripts/generated.py", "def broken(:\n  pass\n")
        self._commit()
        target = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()

        report = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(report["base_sha"], base)
        self.assertEqual(report["target_sha"], target)
        self.assertEqual(len(report["diff_sha256"]), 64)
        self.assertEqual(report["status"], "FINDINGS")
        self.assertIn("python_syntax", {item["category"] for item in report["findings"]})
        self.assertTrue(report["capabilities"]["read_only"])


    def test_commit_diff_allows_only_reviewed_line_development_entrypoint(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        self._write("line_development.py", "VALUE = 2\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()

        report = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["findings_count"], 0)
        self.assertEqual(report["changed_paths"], ["line_development.py"])

    def test_commit_diff_allows_only_dev_notes_schema_file(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        self._write("dev_notes/schema.py", "VALUE = 2\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()

        report = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["findings_count"], 0)
        self.assertEqual(report["changed_paths"], ["dev_notes/schema.py"])

        base = target
        self._write("dev_notes/other.py", "VALUE = 3\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        blocked = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(blocked["status"], "FINDINGS")
        finding = next(
            item for item in blocked["findings"]
            if item["category"] == "path_policy"
        )
        self.assertEqual(finding["evidence"]["path"], "dev_notes/other.py")
        self.assertEqual(finding["severity"], "CRITICAL")

    def test_commit_diff_allows_only_autonomous_loop_task_catalog_at_github_root(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        self._write(".github/autonomous-loop-task-catalog.json", '{"tasks": []}\n')
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()

        allowed = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(allowed["status"], "PASS")
        self.assertEqual(allowed["findings_count"], 0)
        self.assertEqual(
            allowed["changed_paths"],
            [".github/autonomous-loop-task-catalog.json"],
        )

        base = target
        self._write(".github/unreviewed-policy.json", '{"enabled": false}\n')
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        blocked = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(blocked["status"], "FINDINGS")
        finding = next(
            item for item in blocked["findings"]
            if item["category"] == "path_policy"
        )
        self.assertEqual(
            finding["evidence"]["path"], ".github/unreviewed-policy.json"
        )
        self.assertEqual(finding["severity"], "CRITICAL")

    def test_commit_diff_still_blocks_other_repository_root_files(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        self._write("app.py", "VALUE = 2\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()

        report = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(report["status"], "FINDINGS")
        finding = next(
            item for item in report["findings"]
            if item["category"] == "path_policy"
        )
        self.assertEqual(finding["category"], "path_policy")
        self.assertEqual(finding["evidence"]["path"], "app.py")
        self.assertEqual(finding["severity"], "CRITICAL")

    def test_commit_diff_allows_only_exact_trusted_attestation_documents(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        allowed_paths = [
            "docs/security/recovery-ai-trusted-attestation-design.md",
            "docs/security/trusted-receipt-runtime-integration-map.md",
        ]
        for allowed_path in allowed_paths:
            self._write(allowed_path, "# Trusted attestation design\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()

        allowed = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(allowed["status"], "PASS")
        self.assertEqual(allowed["findings_count"], 0)
        self.assertEqual(allowed["changed_paths"], allowed_paths)

        base = target
        self._write("docs/security/unreviewed-policy.md", "# Unreviewed policy\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        blocked = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(blocked["status"], "FINDINGS")
        finding = next(
            item for item in blocked["findings"]
            if item["category"] == "path_policy"
        )
        self.assertEqual(
            finding["evidence"]["path"], "docs/security/unreviewed-policy.md"
        )
        self.assertEqual(finding["severity"], "CRITICAL")

    def test_commit_diff_checks_valid_and_invalid_javascript_syntax(self) -> None:
        if shutil.which("node") is None:
            self.skipTest("Node.js is required for JavaScript syntax validation")
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        self._write("tests/valid.js", "const answer = 42;\n")
        self._commit()
        valid_target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        valid = scan_commit_diff(
            self.root, base_sha=base, target_sha=valid_target
        )
        self.assertEqual(valid["status"], "PASS")
        self.assertEqual(valid["files_scanned"], 1)

        self._write("tests/invalid.js", "function broken( {\n")
        self._commit()
        invalid_target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        invalid = scan_commit_diff(
            self.root, base_sha=valid_target, target_sha=invalid_target
        )
        self.assertEqual(invalid["status"], "FINDINGS")
        finding = next(
            item for item in invalid["findings"]
            if item["category"] == "javascript_syntax"
        )
        self.assertEqual(finding["evidence"]["path"], "tests/invalid.js")
        self.assertEqual(finding["severity"], "HIGH")

    def test_javascript_scan_fails_closed_when_node_is_unavailable(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        self._write("tests/valid.js", "const answer = 42;\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        with patch("scripts.rea_readonly_scanner.shutil.which", return_value=None):
            with self.assertRaisesRegex(ScanBlocked, "javascript_parser_unavailable"):
                scan_commit_diff(self.root, base_sha=base, target_sha=target)

    def test_commit_diff_works_from_fetch_depth_one_local_clone(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        shallow_root = self.root.parent / "shallow-review"
        subprocess.run(
            ["git", "clone", "--depth=1", f"file://{self.root}", str(shallow_root)],
            check=True, capture_output=True, text=True,
        )
        shallow = subprocess.check_output(
            ["git", "rev-parse", "--is-shallow-repository"],
            cwd=shallow_root, text=True,
        ).strip()
        self.assertEqual(shallow, "true")
        self.assertEqual(
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=shallow_root, text=True
            ).strip(),
            base,
        )
        review_root = self.root.parent / "coordinator-review"
        subprocess.run(
            ["git", "clone", "--no-hardlinks", str(shallow_root), str(review_root)],
            check=True, capture_output=True, text=True,
        )
        self.assertEqual(
            subprocess.check_output(
                ["git", "rev-parse", "--is-shallow-repository"],
                cwd=review_root, text=True,
            ).strip(),
            "true",
        )
        subprocess.run(
            ["git", "config", "user.email", "rea-tests@example.invalid"],
            cwd=review_root, check=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "REA tests"],
            cwd=review_root, check=True,
        )
        generated = review_root / "scripts" / "generated.py"
        generated.write_text("VALUE = 2\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "scripts/generated.py"], cwd=review_root, check=True
        )
        subprocess.run(
            ["git", "commit", "-qm", "generated patch"],
            cwd=review_root, check=True,
        )
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=review_root, text=True
        ).strip()
        report = scan_commit_diff(
            review_root, base_sha=base, target_sha=target
        )
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["changed_paths"], ["scripts/generated.py"])

    def test_commit_diff_blocks_invalid_sha(self) -> None:
        with self.assertRaises(ScanBlocked):
            scan_commit_diff(self.root, base_sha="not-a-sha", target_sha="0" * 40)

    def test_commit_diff_reports_missing_base_commit(self) -> None:
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        with self.assertRaisesRegex(ScanBlocked, "base_commit_unavailable"):
            scan_commit_diff(
                self.root, base_sha="0" * 40, target_sha=target
            )

    def test_commit_diff_blocks_unrelated_base_history(self) -> None:
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        tree = subprocess.check_output(
            ["git", "rev-parse", f"{target}^{{tree}}"], cwd=self.root, text=True
        ).strip()
        unrelated = subprocess.check_output(
            ["git", "commit-tree", tree, "-m", "unrelated history"],
            cwd=self.root, text=True,
        ).strip()
        with self.assertRaises(ScanBlocked):
            scan_commit_diff(self.root, base_sha=unrelated, target_sha=target)

    def test_commit_diff_blocks_unrelated_target_history(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        subprocess.run(
            ["git", "checkout", "--orphan", "unrelated-history"],
            cwd=self.root, check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "rm", "-rf", "."], cwd=self.root, check=True,
            capture_output=True,
        )
        self._write("scripts/unrelated.py", "VALUE = 9\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        with self.assertRaisesRegex(ScanBlocked, "base_commit_not_ancestor"):
            scan_commit_diff(self.root, base_sha=base, target_sha=target)

    def test_commit_diff_flags_deleted_tests(self) -> None:
        base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        (self.root / "tests" / "valid.json").unlink()
        self._commit()
        target = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.root, text=True).strip()
        report = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertIn("deleted_file", {item["category"] for item in report["findings"]})

    def test_dirty_worktree_blocks_sha_bound_evidence(self) -> None:
        self._write("scripts/good.py", "VALUE = 2\n")
        with self.assertRaises(ScanBlocked):
            scan_repository(self.root)
    def test_untracked_file_blocks_sha_bound_evidence(self) -> None:
        self._write("tests/untracked.txt", "UNTRACKED = 1\n")
        with self.assertRaises(ScanBlocked):
            scan_repository(self.root)

    def test_git_index_paths_preserve_newlines_and_unicode(self) -> None:
        self._write("scripts/日本語\nname.py", "VALUE = 2\n")
        self._commit()
        report = scan_repository(self.root)
        self.assertEqual(report["status"], "PASS")
        self.assertGreaterEqual(report["files_scanned"], 4)

    def test_assume_unchanged_index_flag_blocks_scan(self) -> None:
        subprocess.run(
            ["git", "update-index", "--assume-unchanged", "scripts/good.py"],
            cwd=self.root, check=True,
        )
        with self.assertRaises(ScanBlocked):
            scan_repository(self.root)

    def test_symlink_is_not_followed(self) -> None:
        outside = self.root.parent / "rea-outside-secret.txt"
        outside.write_text("private marker", encoding="utf-8")
        try:
            link = self.root / "scripts" / "outside.py"
            link.symlink_to(outside)
            self._commit()
            report = scan_repository(self.root)
            self.assertNotIn("private marker", json.dumps(report))
            self.assertNotIn("outside.py", [f["evidence"]["path"] for f in report["findings"]])
        finally:
            outside.unlink(missing_ok=True)



    def test_commit_diff_allows_only_exact_autonomous_sheets_ledger_module(self) -> None:
        base = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        self._write("agents/sheets/autonomous_ledger.py", "VALUE = 2\\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()

        allowed = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(allowed["status"], "PASS")
        self.assertEqual(allowed["findings_count"], 0)
        self.assertEqual(
            allowed["changed_paths"], ["agents/sheets/autonomous_ledger.py"]
        )

        base = target
        self._write("agents/sheets/unreviewed_module.py", "VALUE = 3\\n")
        self._commit()
        target = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.root, text=True
        ).strip()
        blocked = scan_commit_diff(self.root, base_sha=base, target_sha=target)
        self.assertEqual(blocked["status"], "FINDINGS")
        finding = next(
            item for item in blocked["findings"]
            if item["category"] == "path_policy"
        )
        self.assertEqual(
            finding["evidence"]["path"], "agents/sheets/unreviewed_module.py"
        )
        self.assertEqual(finding["severity"], "CRITICAL")


if __name__ == "__main__":
    unittest.main()


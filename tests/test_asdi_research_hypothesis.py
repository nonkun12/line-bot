import copy
import unittest

from core.asdi_research_hypothesis import (
    HypothesisValidationError,
    validate_research_hypothesis,
)


def valid_plan():
    return {
        "hypothesis_id": "research-001",
        "title": "Reduce parser failure rate",
        "problem_statement": "The parser fails on bounded malformed inputs.",
        "mechanism": "Add explicit normalization before parsing.",
        "expected_effect": "Improve parser benchmark score.",
        "falsification_criterion": "No target gain or any protected regression.",
        "evidence_basis": "Existing regression cases identify the failure class.",
        "target_benchmark_ids": ["parser-robustness"],
        "protected_benchmark_ids": ["parser-valid-input"],
        "minimum_effect": 0.02,
        "proposed_paths": ["core/parser.py", "tests/test_parser.py"],
        "cost_ceiling_usd": 0,
    }


class ResearchHypothesisContractTests(unittest.TestCase):
    def test_valid_plan_is_canonical_and_has_no_authority(self):
        result = validate_research_hypothesis(valid_plan())
        self.assertEqual(len(result["sha256"]), 64)
        self.assertTrue(result["requires_human_approval"])
        self.assertFalse(any(result["authority"].values()))

    def test_key_order_does_not_change_fingerprint(self):
        plan = valid_plan()
        reordered = dict(reversed(list(plan.items())))
        self.assertEqual(
            validate_research_hypothesis(plan)["sha256"],
            validate_research_hypothesis(reordered)["sha256"],
        )

    def test_missing_falsification_criterion_rejected(self):
        plan = valid_plan()
        del plan["falsification_criterion"]
        with self.assertRaisesRegex(HypothesisValidationError, "falsification_criterion_required"):
            validate_research_hypothesis(plan)

    def test_paid_cost_rejected(self):
        plan = valid_plan()
        plan["cost_ceiling_usd"] = 0.01
        with self.assertRaisesRegex(HypothesisValidationError, "free_only_cost_ceiling_required"):
            validate_research_hypothesis(plan)

    def test_path_escape_rejected(self):
        plan = valid_plan()
        plan["proposed_paths"] = ["core/../../.github/workflows/unsafe.yml"]
        with self.assertRaisesRegex(HypothesisValidationError, "proposed_paths_out_of_scope"):
            validate_research_hypothesis(plan)

    def test_duplicate_or_overlapping_benchmarks_rejected(self):
        plan = valid_plan()
        plan["protected_benchmark_ids"] = ["parser-robustness"]
        with self.assertRaisesRegex(HypothesisValidationError, "benchmark_sets_overlap_or_duplicate"):
            validate_research_hypothesis(plan)

    def test_non_finite_threshold_rejected(self):
        plan = valid_plan()
        plan["minimum_effect"] = float("nan")
        with self.assertRaisesRegex(HypothesisValidationError, "minimum_effect_out_of_range"):
            validate_research_hypothesis(plan)


if __name__ == "__main__":
    unittest.main()

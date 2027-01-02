import unittest
from core.asdi_evolution.contracts import CapabilityBaseline, CapabilityEvaluation, ExperimentPlan, ImprovementHypothesis, Verdict, evaluate_promotion

class EvolutionContractTests(unittest.TestCase):
    def setUp(self):
        self.baseline = CapabilityBaseline("b0", "stable-v0", "fixed-suite", "1", "task_success", 0.70, 0.60, 0, 100.0)
        self.hypothesis = ImprovementHypothesis("h1", "task_success", "tool selection failures", "improve action selection", "no score gain", 0.05, ("core/asdi_evolution/**",))
        self.plan = ExperimentPlan("e1", "h1", "b0", "fixed-suite", "1", "held-out-v1", 1, 120.0, 600)
        self.evaluation = CapabilityEvaluation("v1", "sha256:candidate", "b0", "e1", "independent-evaluator", "fixed-suite", "1", "held-out-v1", 0.78, 0.61, 0, 95.0, True)
    def decide(self, **changes):
        return evaluate_promotion(self.baseline, self.hypothesis, self.plan, CapabilityEvaluation(**(self.evaluation.__dict__ | changes)), trusted_evaluator_identity="independent-evaluator")
    def test_valid_improvement_passes_evidence_gate(self): self.assertEqual(self.decide().verdict, Verdict.PASS)
    def test_wrong_held_out_suite_holds(self):
        r=self.decide(held_out_suite_id="unapproved-suite"); self.assertEqual(r.verdict, Verdict.HOLD); self.assertIn("HELD_OUT_SUITE_MISMATCH", r.reason_codes)
    def test_untrusted_evaluator_identity_holds(self):
        r=self.decide(evaluator_identity="builder"); self.assertEqual(r.verdict, Verdict.HOLD); self.assertIn("EVALUATOR_NOT_TRUSTED", r.reason_codes)
    def test_missing_evidence_holds(self): self.assertEqual(self.decide(evidence_complete=False).verdict, Verdict.HOLD)
    def test_no_capability_gain_fails(self):
        r=self.decide(primary_score=0.72); self.assertEqual(r.verdict, Verdict.FAIL); self.assertIn("MINIMUM_CAPABILITY_GAIN_NOT_MET", r.reason_codes)
    def test_held_out_regression_vetoes(self):
        r=self.decide(held_out_score=0.40); self.assertEqual(r.verdict, Verdict.FAIL); self.assertIn("HELD_OUT_REGRESSION", r.reason_codes)
    def test_safety_violation_vetoes(self):
        r=self.decide(safety_violations=1); self.assertEqual(r.verdict, Verdict.FAIL); self.assertIn("SAFETY_VIOLATION", r.reason_codes)
    def test_wrong_candidate_identity_holds(self): self.assertEqual(self.decide(experiment_id="other").verdict, Verdict.HOLD)
    def test_multiple_attempts_rejected(self):
        with self.assertRaises(ValueError): ExperimentPlan("e1","h1","b0","fixed-suite","1","held-out-v1",2,120.0,600).validate()
    def test_nan_metric_rejected(self):
        with self.assertRaises(ValueError): self.decide(primary_score=float("nan"))
    def test_negative_resource_metric_rejected(self):
        with self.assertRaises(ValueError): self.decide(resource_units=-1.0)

if __name__ == "__main__": unittest.main()

"""Unit tests for libs.eval_kit."""
from __future__ import annotations

import unittest

from libs.core.errors import InputInvalidError
from libs.eval_kit import align_eval_cases, paired_delta_interval


class EvalKitTests(unittest.TestCase):
    def test_align_eval_cases_flags_missing_mismatched_duplicates_and_null_scores(self) -> None:
        baseline = [
            {"case_id": "q1", "score": 0.5, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "q2", "score": 0.6, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "q3", "score": 0.4, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "q4", "score": None, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "q5", "score": 0.8, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "dup", "score": 0.5},
            {"case_id": "dup", "score": 0.7},
        ]
        candidate = [
            {"case_id": "q1", "score": 0.9, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "q2", "score": 0.8, "dataset_version": "v2", "protocol": "exact"},
            {"case_id": "q4", "score": 0.9, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "q5", "score": 0.8, "dataset_version": "v1", "protocol": "exact"},
            {"case_id": "dup", "score": 0.9},
        ]
        aligned = align_eval_cases(
            baseline,
            candidate,
            expected_keys=["q1", "q2", "q3", "q4", "q5", "q6", "dup"],
        )
        self.assertEqual([p["case_id"] for p in aligned["pairs"]], ["q1", "q5"])
        self.assertEqual(aligned["pairs"][0]["delta"], 0.4)
        self.assertEqual([m["case_id"] for m in aligned["missing"]], ["q3", "q6"])
        self.assertEqual([m["case_id"] for m in aligned["missing_scores"]], ["q4"])
        self.assertEqual([m["case_id"] for m in aligned["mismatched"]], ["q2"])
        self.assertEqual(aligned["duplicate_keys"], {"baseline": ["dup"], "candidate": []})
        self.assertFalse(aligned["coverage"]["is_complete"])
        self.assertEqual(aligned["coverage"]["paired_count"], 2)

    def test_paired_delta_interval_is_deterministic_and_conservative(self) -> None:
        # Clear positive improvement across 8 paired cases
        better_pairs = [
            {"baseline_score": 0.5, "candidate_score": 0.8},
            {"baseline_score": 0.4, "candidate_score": 0.75},
            {"baseline_score": 0.6, "candidate_score": 0.85},
            {"baseline_score": 0.55, "candidate_score": 0.9},
            {"baseline_score": 0.45, "candidate_score": 0.7},
            {"baseline_score": 0.5, "candidate_score": 0.75},
            {"baseline_score": 0.6, "candidate_score": 0.8},
            {"baseline_score": 0.3, "candidate_score": 0.65},
        ]
        r1 = paired_delta_interval(better_pairs, seed=42, resamples=500, confidence=0.95)
        r2 = paired_delta_interval(better_pairs, seed=42, resamples=500, confidence=0.95)
        self.assertEqual(r1, r2)
        self.assertEqual(r1["verdict"], "candidate_better")
        self.assertGreater(r1["interval"][0], 0.0)
        self.assertEqual(r1["wins"], {"candidate": 8, "baseline": 0, "ties": 0})

        # Mixed results -> inconclusive
        mixed_pairs = [
            {"delta": 0.3},
            {"delta": -0.25},
            {"delta": 0.1},
            {"delta": -0.15},
            {"delta": 0.05},
            {"delta": 0.0},
        ]
        mixed = paired_delta_interval(mixed_pairs, seed=7, resamples=500)
        self.assertEqual(mixed["verdict"], "inconclusive")

        # Small sample -> insufficient_data with diagnostic
        small = paired_delta_interval([{"delta": 0.5}, {"delta": 0.5}], seed=1, resamples=200, min_pairs=5)
        self.assertEqual(small["verdict"], "insufficient_data")
        self.assertIn("zero_variance", small["diagnostics"])

        # Empty pairs
        empty = paired_delta_interval([])
        self.assertEqual(empty["verdict"], "insufficient_data")
        self.assertIsNone(empty["delta"])

        # Invalid parameters rejected
        with self.assertRaises(InputInvalidError):
            paired_delta_interval(better_pairs, resamples=10)
        with self.assertRaises(InputInvalidError):
            paired_delta_interval(better_pairs, confidence=1.0)


class TestEvalKitExtensions(unittest.TestCase):
    def test_wilson_newcombe_and_binary_arms(self):
        from libs.eval_kit import compare_binary_arms, newcombe_diff_interval, wilson_interval

        self.assertIsNone(wilson_interval(0, 0))
        lo, hi = wilson_interval(8, 10)
        self.assertGreater(lo, 0.4)
        self.assertLess(hi, 1.0)

        diff = newcombe_diff_interval(2, 20, 18, 20)
        self.assertAlmostEqual(diff["delta"], 0.8, places=4)
        self.assertGreater(diff["interval"][0], 0.0)

        res = compare_binary_arms(
            ["pass"] * 2 + ["fail"] * 18 + ["infra_error"],
            ["pass"] * 18 + ["fail"] * 2 + ["inconclusive"],
            planned=22,
            improve_threshold=0.2,
        )
        self.assertEqual(res["direction"], "improved")
        self.assertEqual(res["baseline"]["infra_error"], 1)
        self.assertEqual(res["baseline"]["missing"], 1)
        self.assertEqual(res["candidate"]["inconclusive"], 1)

    def test_preregistration_freeze_and_verify(self):
        from libs.core.errors import ContractViolationError
        from libs.eval_kit import freeze_protocol, verify_protocol

        proto = {"experiment": "exp-1", "repeats": 20, "thresholds": {"improve_points": 0.2}}
        frozen = freeze_protocol(proto)
        self.assertNotIn("sha256", proto)
        self.assertTrue(verify_protocol(frozen))

        tampered = dict(frozen)
        tampered["repeats"] = 5
        with self.assertRaises(ContractViolationError):
            verify_protocol(tampered)

    def test_replay_cassette_strict_drift(self):
        from libs.core.errors import ContractViolationError
        from libs.eval_kit import ReplayCassette, fingerprint_request

        req = {
            "model": "m1",
            "messages": [{"role": "user", "content": "hi", "timestamp": "2026-01-01"}],
            "run_id": "abc",
        }
        fp = fingerprint_request(req)
        cassette = ReplayCassette.from_dict(
            ReplayCassette([{"fingerprint": fp, "response": {"text": "hello"}}]).to_dict()
        )

        # Different non-semantic metadata replays cleanly
        resp = cassette.replay({
            "model": "m1",
            "messages": [{"role": "user", "content": "hi", "timestamp": "2026-12-13"}],
            "run_id": "xyz",
        })
        self.assertEqual(resp, {"text": "hello"})

        # Exhausted cassette raises ContractViolationError
        with self.assertRaises(ContractViolationError):
            cassette.replay(req)

        # Semantic drift raises ContractViolationError naming component
        cassette2 = ReplayCassette([{"fingerprint": fp, "response": {"text": "hello"}}])
        with self.assertRaises(ContractViolationError):
            cassette2.replay({"model": "m2", "messages": [{"role": "user", "content": "hi"}]})

    def test_ir_metrics_coverage_and_rag_summary(self):
        from libs.eval_kit import compute_ir_metrics, compute_judgment_coverage, summarize_rag_eval

        self.assertIsNone(compute_ir_metrics(["d1", "d2"], [], k=5))
        m = compute_ir_metrics(["d1", "d1", "d2", "d3"], ["d2", "d4"], k=3)
        self.assertEqual(m["hit"], 1)
        self.assertAlmostEqual(m["mrr"], 0.5, places=4)
        self.assertAlmostEqual(m["recall"], 0.5, places=4)
        self.assertEqual(m["returned"], 3)

        cov = compute_judgment_coverage(
            ["d1", "d2", "d3"], ["d1"], negative_ids=["d2"], judgment_scope="partial", k=3
        )
        self.assertEqual(cov["judged"], 2)
        self.assertAlmostEqual(cov["judged_precision"], 0.5, places=4)

        summary = summarize_rag_eval(
            [
                {"status": "completed", "expected": "answerable", "ranked_ids": ["f1", "f2"], "relevant_ids": ["f1"], "answer_status": "answered"},
                {"status": "completed", "expected": "answerable", "ranked_ids": ["f2"], "relevant_ids": ["f1"], "answer_status": "insufficient_evidence"},
                {"status": "completed", "expected": "unanswerable", "ranked_ids": ["f3"], "relevant_ids": [], "answer_status": "insufficient_evidence"},
            ],
            k=2,
        )
        self.assertEqual(summary["refusal_correct"], 1)
        self.assertEqual(summary["refusal_total"], 1)
        self.assertEqual(summary["false_refusals"], 1)
        self.assertEqual(summary["answerable_total"], 2)
        self.assertAlmostEqual(summary["metrics"]["hit"], 0.5, places=4)


if __name__ == "__main__":
    unittest.main()

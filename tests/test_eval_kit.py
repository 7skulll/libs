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


if __name__ == "__main__":
    unittest.main()

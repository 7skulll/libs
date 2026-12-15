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


class TestPromptPrefixDrift(unittest.TestCase):
    BEFORE = {
        "identity": {"model": "m1", "tokenizer": "t1"},
        "blocks": [
            {"digest": "s1", "region": "system", "tokens": 16},
            {"digest": "t1", "region": "tools", "tokens": 16},
            {"digest": "u1", "region": "messages[0]", "tokens": 16},
        ],
    }

    def _after(self, *blocks, identity=None):
        return {
            "identity": identity if identity is not None else {"model": "m1", "tokenizer": "t1"},
            "blocks": list(blocks),
        }

    def test_locates_first_divergence_and_shared_full_blocks(self):
        from libs.eval_kit import diff_prompt_prefix

        after = self._after(
            {"digest": "s1", "region": "system", "tokens": 16},
            {"digest": "t1", "region": "tools", "tokens": 16},
            {"digest": "u2", "region": "messages[0]", "tokens": 16},
        )
        report = diff_prompt_prefix(
            self.BEFORE, after, block_size=16, identity_fields=["model", "tokenizer"]
        )
        self.assertEqual(report["shared_blocks"], 2)
        self.assertEqual(report["shared_full_blocks"], 2)
        self.assertEqual(report["shared_tokens"], 32)
        self.assertEqual(report["block_counts"], {"before": 3, "after": 3})
        self.assertEqual(report["first_divergence"]["index"], 2)
        self.assertEqual(report["first_divergence"]["reason"], "digest_mismatch")
        self.assertEqual(report["first_divergence"]["before"]["region"], "messages[0]")
        self.assertEqual(report["first_divergence"]["after"]["digest"], "u2")
        self.assertEqual(report["incompatible"], [])
        self.assertEqual(report["unknown"], [])

        identical = diff_prompt_prefix(self.BEFORE, self.BEFORE, block_size=16)
        self.assertIsNone(identical["first_divergence"])
        self.assertEqual(identical["shared_full_blocks"], 3)

    def test_region_relabel_and_shorter_side_do_not_break_comparison(self):
        from libs.eval_kit import diff_prompt_prefix

        relabeled = diff_prompt_prefix(
            self.BEFORE,
            self._after(
                {"digest": "s1", "region": "prelude", "tokens": 16},
                {"digest": "t1", "region": "tools", "tokens": 16},
                {"digest": "u1", "region": "messages[0]", "tokens": 16},
            ),
            block_size=16,
        )
        self.assertEqual(relabeled["shared_full_blocks"], 3)
        self.assertIsNone(relabeled["first_divergence"])

        truncated = diff_prompt_prefix(
            self.BEFORE,
            self._after(
                {"digest": "s1", "region": "system", "tokens": 16},
                {"digest": "t1", "region": "tools", "tokens": 16},
            ),
            block_size=16,
        )
        self.assertEqual(truncated["first_divergence"]["reason"], "missing_in_after")
        self.assertEqual(truncated["first_divergence"]["index"], 2)
        self.assertIsNone(truncated["first_divergence"]["after"])

    def test_partial_block_stops_full_block_reuse(self):
        from libs.eval_kit import diff_prompt_prefix

        report = diff_prompt_prefix(
            self.BEFORE,
            self._after(
                {"digest": "s1", "region": "system", "tokens": 8},
                {"digest": "t1", "region": "tools", "tokens": 16},
                {"digest": "u1", "region": "messages[0]", "tokens": 16},
            ),
            block_size=16,
        )
        self.assertEqual(report["shared_blocks"], 3)
        self.assertEqual(report["shared_full_blocks"], 0)
        self.assertEqual(report["shared_tokens"], 0)

    def test_identity_mismatch_zeroes_reuse_and_missing_evidence_is_separate(self):
        from libs.eval_kit import diff_prompt_prefix

        mismatched = diff_prompt_prefix(
            self.BEFORE,
            self._after(*self.BEFORE["blocks"], identity={"model": "m2", "tokenizer": "t1"}),
            block_size=16,
            identity_fields=["model", "tokenizer"],
        )
        self.assertEqual(mismatched["shared_full_blocks"], 0)
        self.assertEqual(mismatched["shared_tokens"], 0)
        self.assertIsNone(mismatched["first_divergence"])
        self.assertEqual(mismatched["incompatible"], [
            {"field": "model", "before": "m1", "after": "m2"},
        ])

        partial_evidence = diff_prompt_prefix(
            self.BEFORE,
            self._after(*self.BEFORE["blocks"], identity={"model": "m1"}),
            block_size=16,
            identity_fields=["model", "adapter"],
        )
        self.assertEqual(partial_evidence["unknown"], [
            {"reason": "missing_identity_field", "field": "adapter", "side": "before"},
            {"reason": "missing_identity_field", "field": "adapter", "side": "after"},
        ])
        self.assertEqual(partial_evidence["shared_full_blocks"], 3)

        bare_sequences = diff_prompt_prefix(
            self.BEFORE["blocks"], self.BEFORE["blocks"], block_size=16
        )
        self.assertEqual(bare_sequences["shared_tokens"], 48)

    def test_rejects_invalid_blocks_and_parameters(self):
        from libs.eval_kit import diff_prompt_prefix

        with self.assertRaises(InputInvalidError):
            diff_prompt_prefix(self.BEFORE, self.BEFORE, block_size=0)
        with self.assertRaises(InputInvalidError):
            diff_prompt_prefix(self.BEFORE, self.BEFORE, block_size=16, identity_fields="model")
        with self.assertRaises(InputInvalidError):
            diff_prompt_prefix(self.BEFORE, "not-blocks", block_size=16)
        for bad in ({"region": "system"}, {"digest": ""}, {"digest": "s1", "tokens": 17}, "s1"):
            with self.subTest(block=bad), self.assertRaises(InputInvalidError):
                diff_prompt_prefix(self.BEFORE, self._after(bad), block_size=16)


if __name__ == "__main__":
    unittest.main()

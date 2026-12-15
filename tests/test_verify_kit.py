"""Unit tests for libs.verify_kit."""
from __future__ import annotations

import unittest

from libs.core.errors import BudgetExceededError, InputInvalidError
from libs.verify_kit import (
    check_artifact_manifest, diff_artifact_manifests, diff_test_runs, parse_junit_cases,
    summarize_test_attempts,
)


class VerifyKitTests(unittest.TestCase):
    def test_artifact_contract_reports_missing_forbidden_unexpected_and_duplicates(self) -> None:
        paths = ["pkg/template.html", "pkg/private/secret.html", "pkg/debug.log", "pkg/debug.log"]
        members = [{"path": path} for path in reversed(paths)]
        result = check_artifact_manifest(
            members,
            required=["pkg/*.html", "pkg/private/*.html", "pkg/README"],
            allowed=(),
            excluded=["pkg/private/*"],
        )
        self.assertEqual(result, {
            "missing": ["pkg/README", "pkg/private/*.html"],
            "unexpected": ["pkg/debug.log"],
            "forbidden": ["pkg/private/secret.html"],
            "diagnostics": {"duplicate_paths": ["pkg/debug.log"]},
        })
        self.assertEqual(check_artifact_manifest(members)["unexpected"], [])
        self.assertEqual(check_artifact_manifest(members, allowed=["pkg/*"])["unexpected"], [])
        self.assertEqual(check_artifact_manifest([], required=["pkg/*"])["missing"], ["pkg/*"])

    def test_artifact_diff_keeps_unknown_contents_and_duplicates_separate(self) -> None:
        previous = [
            {"path": "same", "sha256": "A" * 64}, {"path": "changed", "sha256": "b" * 64},
            {"path": "unknown"}, {"path": "removed"}, {"path": "duplicate"}, {"path": "duplicate"},
        ]
        current = [
            {"path": "same", "sha256": "a" * 64}, {"path": "changed", "sha256": "c" * 64},
            {"path": "unknown", "sha256": "d" * 64}, {"path": "added"},
        ]
        self.assertEqual(diff_artifact_manifests(previous, current), {
            "added": ["added"], "removed": ["removed"], "changed": ["changed"],
            "incomparable": [
                {"path": "duplicate", "reasons": ["duplicate_path_in_previous"]},
                {"path": "unknown", "reasons": ["missing_sha256"]},
            ],
        })

    def test_artifact_manifest_rejects_invalid_paths_and_hashes(self) -> None:
        for path in ("", "/file", "a//file", "a/../file", "a/./file", "a\\file", "C:file", "dir/"):
            with self.subTest(path=path), self.assertRaises(InputInvalidError):
                check_artifact_manifest([{"path": path}])
        with self.assertRaises(InputInvalidError):
            check_artifact_manifest([], excluded="*.log")
        with self.assertRaises(InputInvalidError):
            diff_artifact_manifests([], [{"path": "p", "sha256": "z" * 64}])

    def test_parse_pytest_and_surefire_junit_reports(self) -> None:
        pytest_xml = b"""<?xml version="1.0" encoding="utf-8"?>
        <testsuites>
          <testsuite name="pytest" tests="4" failures="1" errors="1" skipped="1">
            <testcase classname="tests.test_api" name="test_ok" time="0.12" />
            <testcase classname="tests.test_api" name="test_fail" time="0.25">
              <failure message="AssertionError: expected 200">trace</failure>
            </testcase>
            <testcase classname="tests.test_api" name="test_err" time="0.05">
              <error message="RuntimeError: boom" />
            </testcase>
            <testcase classname="tests.test_api" name="test_skip" time="0.0">
              <skipped message="db unavailable" />
            </testcase>
          </testsuite>
        </testsuites>"""
        parsed = parse_junit_cases(pytest_xml, producer="pytest", run_scope="unit")
        self.assertEqual(
            parsed["summary"],
            {"total": 4, "passed": 1, "failed": 1, "error": 1, "skipped": 1},
        )
        self.assertEqual(parsed["diagnostics"], {"duplicate_keys": [], "empty_report": False})
        by_key = {c["case_key"]: c for c in parsed["cases"]}
        self.assertEqual(by_key["tests.test_api::test_fail"]["outcome"], "failed")
        self.assertEqual(by_key["tests.test_api::test_fail"]["message"], "AssertionError: expected 200")
        self.assertEqual(by_key["tests.test_api::test_err"]["outcome"], "error")
        self.assertEqual(by_key["tests.test_api::test_skip"]["outcome"], "skipped")

        # Maven Surefire single <testsuite> root with duplicate key diagnostic
        surefire_xml = """<testsuite name="com.shop.OrderTest" tests="2">
          <testcase classname="com.shop.OrderTest" name="testPay" time="0.31"/>
          <testcase classname="com.shop.OrderTest" name="testPay" time="0.29"/>
        </testsuite>"""
        sf = parse_junit_cases(surefire_xml, producer="surefire")
        self.assertEqual(sf["summary"]["total"], 2)
        self.assertEqual(sf["diagnostics"]["duplicate_keys"], ["com.shop.OrderTest::testPay"])

    def test_rejects_invalid_and_unsafe_junit_xml(self) -> None:
        with self.assertRaises(InputInvalidError):
            parse_junit_cases(b"<!DOCTYPE testsuite><testsuite/>")
        with self.assertRaises(InputInvalidError):
            parse_junit_cases(b"<html/>")
        with self.assertRaises(InputInvalidError):
            parse_junit_cases(b"")
        with self.assertRaises(BudgetExceededError):
            parse_junit_cases(b"<testsuite/>", max_bytes=5)

    def test_diff_test_runs_detects_missing_scope_regressions_and_duplicates(self) -> None:
        baseline = [
            {"case_key": "a::pass_then_fail", "outcome": "passed"},
            {"case_key": "a::fail_then_pass", "outcome": "failed"},
            {"case_key": "a::still_failing", "outcome": "error"},
            {"case_key": "a::disappeared", "outcome": "failed"},
            {"case_key": "a::now_skipped", "outcome": "passed"},
            {"case_key": "a::dup_case", "outcome": "passed"},
            {"case_key": "a::dup_case", "outcome": "failed"},
        ]
        current = [
            {"case_key": "a::pass_then_fail", "outcome": "failed", "message": "regression"},
            {"case_key": "a::fail_then_pass", "outcome": "passed"},
            {"case_key": "a::still_failing", "outcome": "failed"},
            {"case_key": "a::now_skipped", "outcome": "skipped", "message": "flaky"},
            {"case_key": "a::brand_new_pass", "outcome": "passed"},
            {"case_key": "a::dup_case", "outcome": "passed"},
        ]
        diff = diff_test_runs(
            baseline,
            current,
            expected_scope=["a::disappeared", "a::never_ran"],
        )
        self.assertEqual([c["case_key"] for c in diff["new_failures"]], ["a::pass_then_fail"])
        self.assertEqual([c["case_key"] for c in diff["recovered"]], ["a::fail_then_pass"])
        self.assertEqual([c["case_key"] for c in diff["persistent_failures"]], ["a::still_failing"])
        self.assertEqual([c["case_key"] for c in diff["newly_skipped"]], ["a::now_skipped"])
        self.assertEqual([c["case_key"] for c in diff["not_run"]], ["a::disappeared", "a::never_ran"])
        self.assertEqual([c["case_key"] for c in diff["incomparable"]], ["a::dup_case"])
        self.assertEqual([c["case_key"] for c in diff["new_passes"]], ["a::brand_new_pass"])
        self.assertTrue(diff["summary"]["has_regression"])


class SummarizeTestAttemptsTests(unittest.TestCase):
    ATTEMPTS = [
        {"case_key": "a::flaky", "run_id": "ci-1", "attempt": 1, "outcome": "failed", "message": "timeout"},
        {"case_key": "a::flaky", "run_id": "ci-1", "attempt": 2, "outcome": "passed"},
        {"case_key": "a::clean", "run_id": "ci-1", "attempt": 1, "outcome": "passed"},
        {"case_key": "a::broken", "run_id": "ci-1", "attempt": 1, "outcome": "error"},
        {"case_key": "a::broken", "run_id": "ci-1", "attempt": 2, "outcome": "failed"},
        {"case_key": "a::skipped", "run_id": "ci-1", "attempt": 1, "outcome": "skipped"},
    ]

    def test_classifies_clean_retry_failed_and_skipped_with_evidence(self) -> None:
        result = summarize_test_attempts(self.ATTEMPTS)
        self.assertEqual([c["case_key"] for c in result["clean_pass"]], ["a::clean"])
        self.assertEqual([c["case_key"] for c in result["passed_on_retry"]], ["a::flaky"])
        self.assertEqual([c["case_key"] for c in result["failed"]], ["a::broken"])
        self.assertEqual([c["case_key"] for c in result["skipped"]], ["a::skipped"])
        self.assertEqual(result["incomplete"], [])

        retry = result["passed_on_retry"][0]
        self.assertEqual(retry["first_failure"], {
            "run_id": "ci-1", "shard_id": "", "attempt": 1, "outcome": "failed", "message": "timeout",
        })
        self.assertEqual(retry["terminals"], [{
            "run_id": "ci-1", "shard_id": "", "attempt": 2, "outcome": "passed", "message": None,
        }])
        self.assertEqual(retry["attempt_count"], 2)
        self.assertEqual(retry["observed_runs"], 1)
        self.assertIsNone(result["clean_pass"][0]["first_failure"])
        self.assertEqual(result["summary"], {
            "case_count": 4, "clean_pass_count": 1, "passed_on_retry_count": 1,
            "failed_count": 1, "skipped_count": 1, "incomplete_count": 0,
            "has_failure": True, "has_incomplete": False,
        })

    def test_result_is_independent_of_record_order(self) -> None:
        forward = summarize_test_attempts(self.ATTEMPTS)
        backward = summarize_test_attempts(list(reversed(self.ATTEMPTS)))
        self.assertEqual(forward, backward)

    def test_any_failure_policy_refuses_to_hide_first_failure(self) -> None:
        strict = summarize_test_attempts(self.ATTEMPTS, policy="any_failure")
        self.assertEqual([c["case_key"] for c in strict["failed"]], ["a::broken", "a::flaky"])
        self.assertEqual(strict["passed_on_retry"], [])
        self.assertEqual([c["case_key"] for c in strict["clean_pass"]], ["a::clean"])

    def test_incomplete_cases_carry_reasons_and_diagnostics(self) -> None:
        records = [
            {"case_key": "a::conflict", "attempt": 1, "outcome": "passed"},
            {"case_key": "a::conflict", "attempt": 1, "outcome": "failed"},
            {"case_key": "a::dup_ok", "attempt": 1, "outcome": "passed"},
            {"case_key": "a::dup_ok", "attempt": 1, "outcome": "passed"},
            {"case_key": "a::running", "attempt": 1, "outcome": "passed", "terminal": False},
            {"case_key": "a::sharded", "run_id": "r1", "shard_id": "s1", "attempt": 1, "outcome": "passed"},
        ]
        result = summarize_test_attempts(records, expected_runs={"a::sharded": 2, "a::never": 1})
        reasons = {c["case_key"]: c["reasons"] for c in result["incomplete"]}
        self.assertEqual(reasons, {
            "a::conflict": ["conflicting_duplicates"],
            "a::never": ["no_records", "missing_runs"],
            "a::running": ["missing_terminal"],
            "a::sharded": ["missing_runs"],
        })
        self.assertEqual([c["case_key"] for c in result["clean_pass"]], ["a::dup_ok"])
        self.assertEqual(result["diagnostics"]["policy"], "terminal_attempt")
        self.assertEqual(len(result["diagnostics"]["conflicting_duplicates"]), 1)
        self.assertEqual(result["diagnostics"]["conflicting_duplicates"][0]["records"][0]["outcome"], "passed")
        self.assertEqual(result["diagnostics"]["collapsed_duplicates"], [
            {"case_key": "a::dup_ok", "run_id": "", "shard_id": "", "attempt": 1, "copies": 2},
        ])
        by_key = {c["case_key"]: c for c in result["incomplete"]}
        self.assertEqual(by_key["a::never"]["observed_runs"], 0)
        self.assertEqual(by_key["a::sharded"]["missing_runs"], 1)
        self.assertEqual(by_key["a::running"]["groups_without_terminal"], [{"run_id": "", "shard_id": ""}])

    def test_empty_input_is_valid_and_invalid_input_raises(self) -> None:
        empty = summarize_test_attempts([])
        self.assertEqual(empty["summary"]["case_count"], 0)
        self.assertFalse(empty["summary"]["has_failure"])

        with self.assertRaises(InputInvalidError):
            summarize_test_attempts(self.ATTEMPTS, policy="latest")
        for bad in (
            {"attempt": 1, "outcome": "passed"},
            {"case_key": "a::x", "outcome": "passed"},
            {"case_key": "a::x", "attempt": 0, "outcome": "passed"},
            {"case_key": "a::x", "attempt": 1, "outcome": "flaky"},
            {"case_key": "a::x", "attempt": 1, "outcome": "passed", "terminal": "yes"},
            {"case_key": "a::x", "attempt": 1, "outcome": "passed", "run_id": 7},
        ):
            with self.subTest(record=bad), self.assertRaises(InputInvalidError):
                summarize_test_attempts([bad])
        with self.assertRaises(InputInvalidError):
            summarize_test_attempts(self.ATTEMPTS, expected_runs={"a::clean": 0})
        with self.assertRaises(InputInvalidError):
            summarize_test_attempts(self.ATTEMPTS, expected_runs=["a::clean"])


if __name__ == "__main__":
    unittest.main()

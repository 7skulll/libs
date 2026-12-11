"""Unit tests for libs.audit_kit."""
from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

from libs.audit_kit import (
    build_finding_card,
    dedupe_findings,
    evaluate_security_gate,
    extract_code_context,
    filter_findings,
    finding_fingerprint,
    normalize_repo_path,
    normalize_severity,
    parse_git_diff_hunks,
    parse_sarif,
    run_scanner,
    scope_findings_to_diff,
)
from libs.core.errors import BudgetExceededError, InputInvalidError, SourceUnavailableError


class AuditKitTests(unittest.TestCase):
    def test_severity_and_path_normalization(self) -> None:
        self.assertEqual(normalize_severity("ERROR"), "high")
        self.assertEqual(normalize_severity("warning"), "medium")
        self.assertEqual(normalize_severity("note"), "low")
        self.assertEqual(normalize_severity("CRITICAL"), "critical")
        self.assertEqual(normalize_severity("unknown"), "info")

        self.assertEqual(normalize_repo_path("./src\\api//auth.py"), "src/api/auth.py")
        self.assertEqual(normalize_repo_path("file://app/main.py"), "app/main.py")

    def test_build_finding_card_and_validation(self) -> None:
        self.assertIsNone(
            build_finding_card(rule_id="", title="t", severity="high", file_path="a.py", tool="semgrep")
        )
        card = build_finding_card(
            rule_id="py.sqli",
            title="SQL Injection",
            severity="error",
            file_path="./app/db.py",
            tool="semgrep",
            start_line=10,
            cwe=["cwe-89", "CWE-89"],
            confidence=0.875,
        )
        self.assertIsNotNone(card)
        assert card is not None
        self.assertTrue(card["id"].startswith("finding_"))
        self.assertEqual(card["id"], finding_fingerprint("py.sqli", "app/db.py", 10, "CWE-89"))
        self.assertEqual(card["severity"], "high")
        self.assertEqual(card["end_line"], 10)
        self.assertEqual(card["cwe"], ["CWE-89"])

        with self.assertRaises(InputInvalidError):
            build_finding_card(
                rule_id="r", title="t", severity="low", file_path="a.py", tool="x", confidence=1.5
            )

    def test_parse_sarif_and_dedupe(self) -> None:
        sarif = {
            "version": "2.1.0",
            "runs": [
                {
                    "tool": {
                        "driver": {
                            "name": "Semgrep",
                            "rules": [
                                {
                                    "id": "python.lang.security.sqli",
                                    "shortDescription": {"text": "SQL injection risk"},
                                    "properties": {"tags": ["security", "CWE-89"]},
                                }
                            ],
                        }
                    },
                    "results": [
                        {
                            "ruleId": "python.lang.security.sqli",
                            "level": "error",
                            "message": {"text": "Unsanitized SQL query"},
                            "locations": [
                                {
                                    "physicalLocation": {
                                        "artifactLocation": {"uri": "app/db.py"},
                                        "region": {"startLine": 42, "endLine": 44},
                                    }
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        parsed = parse_sarif(sarif, source_ref="scan.sarif")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["severity"], "high")
        self.assertEqual(parsed[0]["cwe"], ["CWE-89"])

        other = build_finding_card(
            rule_id="codeql/sqli",
            title="SQLi",
            severity="critical",
            file_path="app/db.py",
            tool="codeql",
            start_line=43,
            cwe=["CWE-89"],
            confidence=0.95,
        )
        assert other is not None
        unique, removed = dedupe_findings([parsed[0], other], line_tolerance=2)
        self.assertEqual(removed, 1)
        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0]["severity"], "critical")
        self.assertEqual(unique[0]["tools"], ["Semgrep", "codeql"])
        self.assertEqual(unique[0]["confidence"], 0.95)

        with self.assertRaises(InputInvalidError):
            parse_sarif({"invalid": True})

    def test_diff_hunks_scoping_filtering_and_gate(self) -> None:
        diff = "\n".join(
            [
                "diff --git a/app/db.py b/app/db.py",
                "--- a/app/db.py",
                "+++ b/app/db.py",
                "@@ -10,0 +11,3 @@",
                "+a",
                "+b",
                "+c",
                "+++ /dev/null",
                "@@ -1,2 +0,0 @@",
            ]
        )
        hunks = parse_git_diff_hunks(diff)
        self.assertEqual(hunks, {"app/db.py": [(11, 13)]})

        f1 = build_finding_card(rule_id="r1", title="In diff", severity="high", file_path="app/db.py", tool="s", start_line=12)
        f2 = build_finding_card(rule_id="r2", title="Out diff", severity="critical", file_path="app/db.py", tool="s", start_line=50)
        f3 = build_finding_card(rule_id="r3", title="Test file", severity="high", file_path="tests/t.py", tool="s", start_line=5)
        assert f1 and f2 and f3

        scoped = scope_findings_to_diff([f1, f2, f3], hunks)
        self.assertEqual([f["rule_id"] for f in scoped], ["r1"])

        kept, counts = filter_findings(
            [f1, f2, f3],
            exclude_paths=["tests/*"],
            baseline_fingerprints={f2["id"]},
            min_severity="medium",
        )
        self.assertEqual([f["rule_id"] for f in kept], ["r1"])
        self.assertEqual(counts["exclude_paths"], 1)
        self.assertEqual(counts["baseline"], 1)

        gate = evaluate_security_gate(kept, fail_on=("critical", "high"))
        self.assertFalse(gate["passed"])
        self.assertEqual(gate["blocking_count"], 1)

        gate_ok = evaluate_security_gate(kept, fail_on=("critical",))
        self.assertTrue(gate_ok["passed"])

    def test_extract_code_context_and_traversal_block(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            target = root / "src" / "a.py"
            target.parent.mkdir(parents=True)
            target.write_text("\n".join(f"line_{i}" for i in range(1, 11)) + "\n", encoding="utf-8")

            ctx = extract_code_context(root, "src/a.py", 5, 6, context_lines=1)
            self.assertEqual(ctx["context_start"], 4)
            self.assertEqual(ctx["context_end"], 7)
            self.assertIn(">    5 | line_5", ctx["formatted"])

            with self.assertRaises(InputInvalidError):
                extract_code_context(root, "../outside.py", 1)

            with self.assertRaises(BudgetExceededError):
                extract_code_context(root, "src/a.py", 1, max_file_bytes=5)

    def test_run_scanner_controls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            res = run_scanner([sys.executable, "-c", "print('ok')"], cwd=td, timeout_seconds=5)
            self.assertEqual(res["returncode"], 0)
            self.assertEqual(res["stdout"].strip(), "ok")

            with self.assertRaises(SourceUnavailableError):
                run_scanner(["nonexistent_scanner_binary_xyz_123"], cwd=td)

            with self.assertRaises(BudgetExceededError):
                run_scanner([sys.executable, "-c", "print('x' * 100)"], cwd=td, max_output_bytes=20)

            with self.assertRaises(SourceUnavailableError):
                run_scanner([sys.executable, "-c", "import sys; sys.exit(2)"], cwd=td, ok_returncodes=(0, 1))


if __name__ == "__main__":
    unittest.main()

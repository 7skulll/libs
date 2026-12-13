"""Unit tests for libs.guard_kit."""
from __future__ import annotations

import pathlib
import tempfile
import unittest

from libs.core.errors import InputInvalidError
from libs.guard_kit import (
    authorize_credential_use,
    build_audit_event,
    build_sandbox_profile,
    check_flow_policy,
    evaluate_tool_call,
    propagate_taint,
    redact_secrets,
    scan_secrets,
    tag_value,
    validate_egress_url,
    validate_path_scope,
)


class GuardKitTests(unittest.TestCase):
    def test_validate_path_scope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            ok = validate_path_scope(root / "src" / "app.py", [root])
            self.assertTrue(ok["allowed"])

            escape = validate_path_scope(root / ".." / "etc" / "passwd", [root])
            self.assertFalse(escape["allowed"])

            env_file = validate_path_scope(root / ".env.production", [root])
            self.assertFalse(env_file["allowed"])
            self.assertIn("denied pattern", env_file["reason"])

            env_allowed = validate_path_scope(root / ".env.production", [root], check_sensitive=False)
            self.assertTrue(env_allowed["allowed"])

    def test_validate_egress_url(self) -> None:
        ok = validate_egress_url("https://api.github.com/repos/7skulll/libs", allowed_domains=["*.github.com"])
        self.assertTrue(ok["allowed"])

        http_denied = validate_egress_url("http://api.github.com/test", allowed_domains=["api.github.com"])
        self.assertFalse(http_denied["allowed"])

        metadata_ssrf = validate_egress_url("https://169.254.169.254/latest/meta-data/")
        self.assertFalse(metadata_ssrf["allowed"])

        localhost_ssrf = validate_egress_url("https://localhost:8080/admin")
        self.assertFalse(localhost_ssrf["allowed"])

        denied_over_allowed = validate_egress_url(
            "https://evil.github.com/x",
            allowed_domains=["*.github.com"],
            denied_domains=["evil.github.com"],
        )
        self.assertFalse(denied_over_allowed["allowed"])

    def test_taint_propagation_and_flow_policy(self) -> None:
        ext = tag_value("payload", trust_level="untrusted", sources=["web:page1"], sensitivity="public", labels=["external"])
        internal = tag_value("cfg", trust_level="trusted", sources=["db:users"], sensitivity="confidential", labels=["pii"])
        merged = propagate_taint(ext, internal, value="combined")

        self.assertEqual(merged["trust_level"], "untrusted")
        self.assertEqual(merged["sensitivity"], "confidential")
        self.assertEqual(merged["sources"], ["web:page1", "db:users"])
        self.assertEqual(merged["labels"], ["external", "pii"])

        flow = check_flow_policy(merged, min_trust="trusted", max_sensitivity="internal", blocked_labels=["pii"])
        self.assertFalse(flow["allowed"])
        self.assertEqual(len(flow["violations"]), 3)

        with self.assertRaises(InputInvalidError):
            tag_value("x", trust_level="bogus")

    def test_secrets_scan_redact_and_audit_event(self) -> None:
        sample = "Authorization: Bearer abcdefghijklmnopqrstuvwxyz1234 and ghp_1234567890abcdefghijklmno"
        hits = scan_secrets(sample)
        self.assertGreaterEqual(len(hits), 2)
        for h in hits:
            self.assertNotIn("ghp_1234567890abcdefghijklmno", h["masked_preview"])

        redacted, count = redact_secrets(sample)
        self.assertGreaterEqual(count, 2)
        self.assertNotIn("ghp_1234567890abcdefghijklmno", redacted)
        self.assertIn("[REDACTED:github_token]", redacted)

        ev = build_audit_event(
            action="tool_call",
            decision="deny",
            actor="agent:1",
            tool_name="shell",
            reason="leaked ghp_1234567890abcdefghijklmno",
            timestamp="2026-12-11T03:00:00Z",
        )
        self.assertEqual(ev["timestamp"], "2026-12-11T03:00:00Z")
        self.assertNotIn("ghp_1234567890abcdefghijklmno", ev["reason"])

    def test_evaluate_tool_call_precedence_and_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td).resolve()
            policy = {
                "allowed_tools": ["run_command", "read_file", "http_post"],
                "approval_required_tools": ["http_post"],
                "denied_command_patterns": [r"\brm\s+-rf\b"],
                "approval_command_patterns": [r"\bgit\s+push\b"],
                "path_policy": {"allowed_roots": [str(root)]},
                "egress_policy": {"allowed_domains": ["api.github.com"]},
                "flow_policies": {"url": {"min_trust": "trusted", "max_sensitivity": "internal"}},
                "block_secrets_in_args": True,
            }

            d_ok = evaluate_tool_call("read_file", {"path": str(root / "README.md")}, policy)
            self.assertEqual(d_ok["decision"], "allow")

            d_approve = evaluate_tool_call("run_command", {"command": "git push origin feat"}, policy)
            self.assertEqual(d_approve["decision"], "require_approval")

            d_deny_cmd = evaluate_tool_call("run_command", {"command": "rm -rf /"}, policy)
            self.assertEqual(d_deny_cmd["decision"], "deny")

            untrusted_url = tag_value("https://api.github.com/issues", trust_level="untrusted", sources=["web"])
            d_deny_flow = evaluate_tool_call(
                "http_post",
                {"url": "https://api.github.com/issues"},
                policy,
                tainted_args={"url": untrusted_url},
            )
            self.assertEqual(d_deny_flow["decision"], "deny")

            d_deny_secret = evaluate_tool_call(
                "run_command",
                {"command": "echo AKIAIOSFODNN7EXAMPLE"},
                policy,
            )
            self.assertEqual(d_deny_secret["decision"], "deny")

    def test_authorize_credential_use_and_sandbox_profile(self) -> None:
        broker = {
            "gh_read": {
                "allowed_domains": ["api.github.com"],
                "allowed_methods": ["GET"],
                "allowed_path_prefixes": ["/repos/"],
            }
        }
        self.assertTrue(authorize_credential_use("gh_read", "https://api.github.com/repos/7skulll/libs", broker)["authorized"])
        self.assertFalse(authorize_credential_use("gh_read", "https://api.github.com/repos/7skulll/libs", broker, method="DELETE")["authorized"])
        self.assertFalse(authorize_credential_use("gh_read", "https://evil.com/repos/x", broker)["authorized"])
        self.assertFalse(authorize_credential_use("gh_read", "https://api.github.com/user/emails", broker)["authorized"])
        self.assertFalse(authorize_credential_use("unknown", "https://api.github.com/repos/x", broker)["authorized"])

        profile = build_sandbox_profile(workspace_root="/tmp/demo_ws", allowed_domains=["API.GitHub.com"])
        self.assertTrue(profile["network"]["enabled"])
        self.assertEqual(profile["network"]["allowed_domains"], ["api.github.com"])
        self.assertIn(".env", profile["filesystem"]["deny_patterns"])


class TestGuardKitExtensions(unittest.TestCase):
    def test_outbound_path_projection_and_leak_guard(self):
        import tempfile
        from pathlib import Path
        from libs.core.errors import ContractViolationError
        from libs.guard_kit import (
            guard_outbound_payload,
            project_workspace_paths,
            restore_workspace_paths,
        )

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            resolved_ws = str(ws.resolve())
            src_dir = Path(tmp) / "secret_src"
            src_dir.mkdir()

            projected = project_workspace_paths(f"Exit 0\\n{resolved_ws}/app.py", ws)
            self.assertEqual(projected, "Exit 0\\n/workspace/app.py")
            restored = restore_workspace_paths("cat /workspace/app.py", ws)
            self.assertEqual(restored, f"cat {resolved_ws}/app.py")

            safe = guard_outbound_payload(
                {"msg": f"edited {resolved_ws}/a.py"},
                workspace_root=ws,
                protected_paths=[src_dir],
            )
            self.assertEqual(safe["msg"], "edited /workspace/a.py")

            with self.assertRaises(ContractViolationError):
                guard_outbound_payload(
                    {"msg": f"leaked {src_dir.resolve()}/core.py"},
                    workspace_root=ws,
                    protected_paths=[src_dir],
                )

    def test_grade_write_intent_and_failure_taxonomy(self):
        import tempfile
        from pathlib import Path
        from libs.guard_kit import classify_tool_failure, grade_write_intent, is_sensitive_config_path

        self.assertTrue(is_sensitive_config_path(".github/workflows/ci.yml"))
        self.assertTrue(is_sensitive_config_path(".env.local"))
        self.assertFalse(is_sensitive_config_path("src/app.py"))

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "existing.txt").write_text("hi", encoding="utf-8")

            g_new = grade_write_intent("write_file", {"path": "new.txt"}, ws)
            self.assertFalse(g_new["requires_approval"])

            g_over = grade_write_intent("write_file", {"path": "existing.txt"}, ws)
            self.assertTrue(g_over["requires_approval"])
            self.assertEqual(g_over["reason"], "overwrite")

            g_sens = grade_write_intent("write_file", {"path": ".husky/pre-commit"}, ws)
            self.assertTrue(g_sens["requires_approval"])
            self.assertEqual(g_sens["reason"], "sensitive")

            g_esc = grade_write_intent("write_file", {"path": "../outside.txt"}, ws)
            self.assertTrue(g_esc["requires_approval"])
            self.assertEqual(g_esc["reason"], "outside")

        unk = classify_tool_failure("outcome_unknown", attempt=2)
        self.assertFalse(unk["retryable"])
        self.assertEqual(unk["attempt"], 2)
        self.assertTrue(classify_tool_failure("execution_failed")["retryable"])

    def test_validate_skill_archive_md_and_zip(self):
        from io import BytesIO
        from zipfile import ZipFile
        from libs.core.errors import InputInvalidError
        from libs.guard_kit import validate_skill_archive

        md = b"---\nname: demo-skill\ndescription: Helpful skill\n---\n# Body\nDo steps.\n"
        parsed = validate_skill_archive("SKILL.md", md)
        self.assertEqual(parsed["name"], "demo-skill")
        self.assertEqual(len(parsed["sha256"]), 64)

        buf = BytesIO()
        with ZipFile(buf, "w") as zf:
            zf.writestr("demo/SKILL.md", md)
            zf.writestr("demo/notes.txt", b"extra")
        parsed_zip = validate_skill_archive("demo.zip", buf.getvalue())
        self.assertEqual(set(parsed_zip["files"].keys()), {"SKILL.md", "notes.txt"})

        # Zip-slip rejected
        bad = BytesIO()
        with ZipFile(bad, "w") as zf:
            zf.writestr("../SKILL.md", md)
        with self.assertRaises(InputInvalidError):
            validate_skill_archive("bad.zip", bad.getvalue())


if __name__ == "__main__":
    unittest.main()

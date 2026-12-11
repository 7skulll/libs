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
    redact_structure,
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

    def test_redact_structure_nested_and_immutable(self) -> None:
        secret_a = "sk-proj-1234567890abcdef1234567890abcdef"
        secret_b = "ghp_1234567890abcdef1234567890abcdef1234"
        original = {
            "note": f"key={secret_a}",
            "items": [f"gh={secret_b}", 42, None, True],
            "nested": (f"again {secret_a}", {"ok": "plain"}),
        }
        redacted, count = redact_structure(original)
        self.assertEqual(count, 3)
        self.assertNotIn(secret_a, redacted["note"])
        self.assertNotIn(secret_b, redacted["items"][0])
        self.assertEqual(redacted["items"][1:], [42, None, True])
        self.assertIsInstance(redacted["nested"], tuple)
        self.assertNotIn(secret_a, redacted["nested"][0])
        self.assertEqual(redacted["nested"][1]["ok"], "plain")
        # Must not mutate original input
        self.assertIn(secret_a, original["note"])
        self.assertIn(secret_b, original["items"][0])

        with self.assertRaises(InputInvalidError):
            redact_structure({"ok": "text"}, extra_patterns={"broken": "["})


if __name__ == "__main__":
    unittest.main()

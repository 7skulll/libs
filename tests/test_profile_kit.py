"""Unit tests for libs.profile_kit."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from libs.core.errors import InputInvalidError
from libs.profile_kit import (
    DEFAULT_PROFILE_FILES,
    append_profile_memory,
    apply_profile_deltas,
    diff_profiles,
    evaluate_persona_consistency,
    extract_substantive_text,
    init_profile,
    list_profiles,
    profile_exists,
    read_profile_files,
    render_profile_text,
    resolve_profile_dir,
    resolve_profile_file,
    valid_profile_filename,
    valid_profile_name,
    write_profile_file,
)
from libs.review_kit import (
    dimension_lift_table,
    engagement_score,
    extract_profile_deltas,
    split_top_group,
)


class ProfileKitTests(unittest.TestCase):
    def test_valid_names_and_path_security(self) -> None:
        invalid_names = [
            "",
            "   ",
            ".",
            "..",
            "_template",
            ".hidden",
            "nested/profile",
            r"nested\profile",
            "/absolute",
            "C:relative",
            "bad\x00name",
            "bad\nname",
            None,
            123,
        ]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "profiles"
            root.mkdir()
            for name in invalid_names:
                self.assertFalse(valid_profile_name(name), f"should reject {name!r}")
                self.assertFalse(profile_exists(root, name))  # type: ignore[arg-type]
                with self.assertRaises(InputInvalidError):
                    resolve_profile_dir(root, name)  # type: ignore[arg-type]

            for good in ("中文画像", "creator-01", "my profile", "name.with.dots"):
                self.assertTrue(valid_profile_name(good))
                self.assertEqual(resolve_profile_dir(root, good), (root / good).resolve())

            for bad_file in ("", ".md", ".hidden.md", "note.txt", "../identity.md", r"a\b.md", "a:b.md", "a\x00.md"):
                self.assertFalse(valid_profile_filename(bad_file))
                with self.assertRaises(InputInvalidError):
                    resolve_profile_file(root, "creator-01", bad_file)

            # Symlink escape must be rejected
            outside = Path(td) / "outside"
            outside.mkdir()
            escape_link = root / "escape"
            escape_link.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(InputInvalidError):
                resolve_profile_dir(root, "escape")
            self.assertFalse(profile_exists(root, "escape"))

    def test_init_list_completeness_and_template_copy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "profiles"
            created = init_profile(root, "科技博主")
            self.assertTrue(created.is_dir())
            for fn in DEFAULT_PROFILE_FILES:
                self.assertTrue((created / fn).is_file())

            # Refuses overwrite by default
            with self.assertRaises(InputInvalidError):
                init_profile(root, "科技博主")

            # Untouched template should have 0 completeness
            rows = list_profiles(root)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["name"], "科技博主")
            self.assertEqual(rows[0]["completeness"], 0.0)
            self.assertEqual(rows[0]["description"], "")
            self.assertEqual(rows[0]["missing_files"], list(DEFAULT_PROFILE_FILES))

            # Fill two dimensions and add an extra file
            write_profile_file(root, "科技博主", "identity.md", "# 定位\n\n<!-- comment -->\n硬核拆机评测\n")
            write_profile_file(root, "科技博主", "preferences.md", "# 红线\n\n不做虚假宣传\n")
            write_profile_file(root, "科技博主", "glossary.md", "# 术语表\n\nSoC\n")

            # Internal dirs and stray files must be ignored by list_profiles
            (root / "_template").mkdir()
            (root / ".hidden").mkdir()
            (root / "stray.md").write_text("not a dir", encoding="utf-8")

            rows = list_profiles(root)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["description"], "硬核拆机评测")
            self.assertEqual(rows[0]["filled_files"], ["identity.md", "preferences.md"])
            self.assertEqual(rows[0]["extra_files"], ["glossary.md"])
            self.assertAlmostEqual(rows[0]["completeness"], round(2 / 6, 4))

            # Custom template_dir skips README.md
            tpl = Path(td) / "custom_tpl"
            tpl.mkdir()
            (tpl / "README.md").write_text("# Template Guide\n", encoding="utf-8")
            (tpl / "identity.md").write_text("# Identity\n\n<!-- fill -->\n", encoding="utf-8")
            p2 = init_profile(root, "极简画像", template_dir=tpl)
            self.assertTrue((p2 / "identity.md").is_file())
            self.assertFalse((p2 / "README.md").exists())

    def test_layer_loading_rendering_and_diff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "profiles"
            init_profile(root, "A")
            init_profile(root, "B")

            write_profile_file(root, "A", "identity.md", "# 身份\n\n美食探店\n")
            write_profile_file(root, "A", "audience.md", "# 受众\n\n一线城市上班族\n")
            write_profile_file(root, "A", "platforms.md", "# 平台\n\n小红书图文\n")
            write_profile_file(root, "A", "preferences.md", "# 红线\n\n不接虚假探店\n")
            write_profile_file(root, "A", "extra.md", "# 附加\n\n常用滤镜\n")

            write_profile_file(root, "B", "identity.md", "# 身份\n\n美食探店\n")
            write_profile_file(root, "B", "audience.md", "# 受众\n\n大学生群体\n")
            write_profile_file(root, "B", "style.md", "# 风格\n\n幽默快节奏\n")

            plan_files = read_profile_files(root, "A", layer="plan")
            self.assertEqual([r["filename"] for r in plan_files], ["identity.md", "audience.md", "preferences.md"])

            publish_text = render_profile_text(root, "A", layer="publish")
            self.assertIn("小红书图文", publish_text)
            self.assertIn("不接虚假探店", publish_text)
            self.assertNotIn("美食探店", publish_text)

            full_text = render_profile_text(root, "A")
            self.assertIn("常用滤镜", full_text)

            self.assertEqual(render_profile_text(root, "不存在", missing_ok=True), "")
            with self.assertRaises(InputInvalidError):
                render_profile_text(root, "不存在")
            with self.assertRaises(InputInvalidError):
                read_profile_files(root, "A", files=["identity.md"], layer="plan")
            with self.assertRaises(InputInvalidError):
                read_profile_files(root, "A", layer="unknown_layer")

            diffs = {row["filename"]: row["status"] for row in diff_profiles(root, "A", "B")}
            self.assertEqual(diffs["identity.md"], "same")
            self.assertEqual(diffs["audience.md"], "changed")
            self.assertEqual(diffs["platforms.md"], "only_a")
            self.assertEqual(diffs["style.md"], "only_b")
            self.assertEqual(diffs["memory.md"], "both_empty")
            self.assertEqual(diffs["extra.md"], "only_a")

    def test_memory_append_and_review_deltas_integration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "profiles"
            init_profile(root, "达人")

            # Hand-written finding should also be caught by dedupe
            write_profile_file(
                root,
                "达人",
                "memory.md",
                "# 经验沉淀\n\n### 2026-12-01 — 手动记录\n- 发现：反常识开头完播率高\n- 行动建议：保留反常识开头\n",
            )
            dup = append_profile_memory(
                root,
                "达人",
                date_str="2026-12-10",
                source="复盘",
                finding="反常识开头完播率高",
                action_hint="继续使用",
            )
            self.assertFalse(dup["written"])
            self.assertTrue(dup["duplicate"])

            first = append_profile_memory(
                root,
                "达人",
                date_str="2026-12-10",
                source="复盘",
                finding="评论区高频询问参数对比表",
                action_hint="每期结尾附对比表",
            )
            self.assertTrue(first["written"])
            self.assertFalse(first["duplicate"])

            second = append_profile_memory(
                root,
                "达人",
                date_str="2026-12-11",
                source="复盘",
                finding="评论区高频询问参数对比表",
                action_hint="每期结尾附对比表",
            )
            self.assertFalse(second["written"])
            self.assertTrue(second["duplicate"])

            # End-to-end integration with review_kit.extract_profile_deltas
            records = [
                {"id": "p1", "likes": 1200, "comments": 90, "hook_type": "实测对比"},
                {"id": "p2", "likes": 950, "comments": 75, "hook_type": "实测对比"},
                {"id": "p3", "likes": 110, "comments": 8, "hook_type": "纯参数朗读"},
                {"id": "p4", "likes": 90, "comments": 6, "hook_type": "纯参数朗读"},
            ]
            for r in records:
                r["_score"] = engagement_score(r)
            top, _, _ = split_top_group(records, top_ratio=0.3)
            lifts = dimension_lift_table(records, ["hook_type"], {r["id"] for r in top}, min_group_size=2)
            deltas = extract_profile_deltas(lifts, source_ref="local://review", fetched_at="2026-12-12T08:00:00Z")
            self.assertEqual(len(deltas), 2)

            # Dry run does not mutate files
            mem_before = (root / "达人" / "memory.md").read_text(encoding="utf-8")
            pref_before = (root / "达人" / "preferences.md").read_text(encoding="utf-8")
            preview = apply_profile_deltas(root, "达人", deltas, dry_run=True)
            self.assertTrue(all(item["dry_run"] and not item["written"] and not item["duplicate"] for item in preview))
            self.assertEqual((root / "达人" / "memory.md").read_text(encoding="utf-8"), mem_before)
            self.assertEqual((root / "达人" / "preferences.md").read_text(encoding="utf-8"), pref_before)

            # Actual apply writes reinforce -> memory.md and avoid -> preferences.md
            applied = apply_profile_deltas(root, "达人", deltas, dry_run=False)
            self.assertTrue(all(item["written"] and not item["duplicate"] for item in applied))
            self.assertIn("实测对比", (root / "达人" / "memory.md").read_text(encoding="utf-8"))
            self.assertIn("纯参数朗读", (root / "达人" / "preferences.md").read_text(encoding="utf-8"))

            # Re-applying is idempotent
            reapplied = apply_profile_deltas(root, "达人", deltas, dry_run=False)
            self.assertTrue(all(not item["written"] and item["duplicate"] for item in reapplied))

    def test_evaluate_persona_consistency_and_caps(self) -> None:
        aligned = evaluate_persona_consistency(
            {
                "positioning": 90,
                "format": 85,
                "audience": 88,
                "tone_narrative": 82,
                "persona_voice": 80,
                "platform_fit": 84,
                "preferences_memory": 90,
            }
        )
        self.assertGreaterEqual(aligned["overall_score"], 80.0)
        self.assertEqual(aligned["verdict"], "consistent")
        self.assertEqual(aligned["gate_verdict"], "pass")
        self.assertFalse(aligned["warning"])
        self.assertTrue(aligned["publish_allowed"])
        self.assertEqual(aligned["caps_applied"], [])
        self.assertEqual(aligned["drifted_dimensions"], [])

        # Positioning < 40 caps score at 59 even if all other dims are 95
        pos_drift = evaluate_persona_consistency(
            {
                "positioning": 30,
                "format": 95,
                "audience": 95,
                "tone_narrative": 95,
                "persona_voice": 95,
                "platform_fit": 95,
                "preferences_memory": 95,
            }
        )
        self.assertGreater(pos_drift["raw_score"], 70.0)
        self.assertEqual(pos_drift["overall_score"], 59.0)
        self.assertEqual(pos_drift["verdict"], "major_drift")
        self.assertEqual(pos_drift["gate_verdict"], "warn")
        self.assertTrue(pos_drift["warning"])
        self.assertTrue(pos_drift["publish_allowed"])
        self.assertEqual(pos_drift["caps_applied"], ["positioning_below_40"])

        # Format < 40 caps score at 69 -> minor_drift
        fmt_drift = evaluate_persona_consistency(
            {"positioning": 90, "format": 35, "audience": 90, "tone_narrative": 90}
        )
        self.assertEqual(fmt_drift["overall_score"], 69.0)
        self.assertEqual(fmt_drift["verdict"], "minor_drift")
        self.assertEqual(fmt_drift["caps_applied"], ["format_below_40"])

        # Redline triggered caps score at 39; blocking=True disallows publish
        redline = evaluate_persona_consistency(
            {"positioning": 95, "format": 95},
            redline_triggered=True,
            blocking=True,
        )
        self.assertEqual(redline["overall_score"], 39.0)
        self.assertEqual(redline["verdict"], "major_drift")
        self.assertFalse(redline["publish_allowed"])
        self.assertEqual(redline["caps_applied"], ["redline_triggered"])

        # Invalid inputs raise InputInvalidError
        with self.assertRaises(InputInvalidError):
            evaluate_persona_consistency({})
        with self.assertRaises(InputInvalidError):
            evaluate_persona_consistency({"positioning": 120})
        with self.assertRaises(InputInvalidError):
            evaluate_persona_consistency({"positioning": True})  # type: ignore[dict-item]
        with self.assertRaises(InputInvalidError):
            evaluate_persona_consistency({"positioning": 80}, consistent_threshold=60, minor_threshold=70)

    def test_extract_substantive_text_strips_comments_headings_and_rules(self) -> None:
        raw = "# 标题\n## 子标题\n<!-- 占位注释\n跨行注释 -->\n---\n\n真正内容\n***\n"
        self.assertEqual(extract_substantive_text(raw), "真正内容")


if __name__ == "__main__":
    unittest.main()

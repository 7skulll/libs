import unittest

from libs.core.errors import ContractViolationError, InputInvalidError
from libs.news_brief import build_news_brief
from libs.recon_kit import build_lead_card


class NewsBriefTests(unittest.TestCase):
    config = {"title": "行业简报", "audience": "科技编辑", "focus": "产品变化"}

    def setUp(self):
        self.lead = build_lead_card(
            title="发布导出预设",
            url="https://example.com/news",
            source_name="产品公告",
            source_key="product",
            source_ref="https://example.com/feed",
            published_at="2026-12-11T01:00:00Z",
            fetched_at="2026-12-11T03:00:00Z",
        )

    def generate(self, request):
        ids = [request["leads"][0]["id"]]
        return {
            "headlines": [{"title": "发布新预设", "summary": "公告披露了导出预设。", "lead_ids": ids}],
            "topics": [{
                "title": "导出预设实测", "angle": "使用同一份素材", "why_now": "刚发布",
                "format": "图文", "next_step": "核对版本", "lead_ids": ids,
            }],
        }

    def test_builds_source_linked_markdown_and_counts_missing_links(self):
        without_link = dict(self.lead, id="unlinked", url="")
        brief = build_news_brief([self.lead, without_link], self.config, generate=self.generate)
        self.assertEqual(brief["excluded_leads"], 1)
        self.assertEqual(len(brief["sources"]), 1)
        self.assertEqual(brief["markdown"].count("[1](<https://example.com/news>)"), 3)
        self.assertIn("## 选题方向", brief["markdown"])
        self.assertIn("2026-12-11T01:00:00Z", brief["markdown"])

    def test_rejects_fabricated_source_ids_and_missing_sections(self):
        def fabricate(request):
            output = self.generate(request)
            output["topics"][0]["lead_ids"] = ["missing"]
            return output

        with self.assertRaisesRegex(ContractViolationError, r"topics\[0\].lead_ids"):
            build_news_brief([self.lead], self.config, generate=fabricate)
        with self.assertRaises(ContractViolationError):
            build_news_brief([self.lead], self.config, generate=lambda _: {"topics": []})

    def test_rejects_empty_duplicate_or_unlinkable_inputs(self):
        for leads in ([], [self.lead, self.lead], [dict(self.lead, url="javascript:link")]):
            with self.subTest(leads=leads), self.assertRaises(InputInvalidError):
                build_news_brief(leads, self.config, generate=self.generate)

    def test_replay_is_stable_and_distinguishes_model_output_from_markup(self):
        def generate(request):
            output = self.generate(request)
            output["topics"][0]["title"] = "<img> [draft]"
            request["leads"][0]["url"] = "https://example.org/changed"
            return output

        one = build_news_brief([self.lead], self.config, generate=generate)
        two = build_news_brief([self.lead], self.config, generate=generate)
        self.assertEqual(one, two)
        self.assertIn(r"\<img\> \[draft\]", one["markdown"])
        self.assertNotIn("example.org/changed", one["markdown"])

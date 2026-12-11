"""Unit tests for libs.core URL/host helpers and libs.recon_kit hotspot/authority capabilities."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from libs.core import (
    InputInvalidError,
    SourceUnavailableError,
    canonical_link_key,
    host_identity,
    normalize_url,
    parse_as_of,
)
from libs.recon_kit import (
    combined_heat_score,
    compute_cross_platform_resonance,
    compute_rank_velocity,
    evaluate_authority,
    hotboard_item_key,
    parse_feed_xml,
    parse_hotboard_payload,
    platform_key,
    resolve_publications,
    tokenize_title,
)


class CoreUrlAndHostTests(unittest.TestCase):
    def test_normalize_url_and_canonical_link_key(self) -> None:
        self.assertEqual(
            normalize_url("https://Example.COM:443/a//b/?utm_source=rss&spm=123&id=9&a=1#frag"),
            "https://example.com/a/b?a=1&id=9",
        )
        self.assertEqual(normalize_url("ftp://example.com/file"), "")

        desktop = canonical_link_key("https://www.thepaper.cn/newsDetail_forward_1001?utm_medium=share")
        mobile = canonical_link_key("http://m.thepaper.cn/newsDetail_forward_1001/amp.html")
        self.assertEqual(desktop, mobile)
        self.assertEqual(desktop, "https://thepaper.cn/newsDetail_forward_1001")

    def test_host_identity_and_platform_key(self) -> None:
        self.assertEqual(host_identity("https://m.thepaper.cn/news/1"), "thepaper.cn")
        self.assertEqual(host_identity("https://www.news.gov.cn/a"), "news.gov.cn")
        self.assertEqual(host_identity("http://127.0.0.1:6688/weibo/hot"), "127.0.0.1/weibo")
        self.assertEqual(platform_key("https://newsnow.busiyi.world/api/s?id=zhihu"), "newsnow:zhihu")
        self.assertEqual(platform_key("http://127.0.0.1:6688/36kr", platform="36kr.com"), "36kr.com")


class FeedXmlTests(unittest.TestCase):
    def test_parse_rss_and_publisher_domain_filter(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>央视报道重要会议</title>
            <link>https://news.google.com/rss/articles/abc</link>
            <source url="https://news.cctv.com/2026/12/11/a.shtml">央视网</source>
            <pubDate>Thu, 11 Dec 2026 03:00:00 GMT</pubDate>
          </item>
          <item>
            <title>第三方转载稿</title>
            <link>https://news.google.com/rss/articles/xyz</link>
            <source url="https://other.example.com/post/1">第三方</source>
          </item>
        </channel></rss>"""
        all_items = parse_feed_xml(xml)
        self.assertEqual(len(all_items), 2)
        self.assertEqual(all_items[0]["published_at"], "2026-12-11T03:00:00Z")

        filtered = parse_feed_xml(xml, publisher_domain="cctv.com")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["title"], "央视报道重要会议")
        self.assertEqual(filtered[0]["canonical_origin_url"], "https://news.cctv.com/2026/12/11/a.shtml")

    def test_parse_atom_and_error_handling(self) -> None:
        atom = """<?xml version="1.0" encoding="utf-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <id>tag:example.com,2026:1</id>
            <title>Atom 条目</title>
            <link rel="alternate" href="https://example.com/posts/1?utm_source=atom"/>
            <link rel="via" href="https://origin.example.org/p/1"/>
            <updated>2026-12-11T02:00:00Z</updated>
          </entry>
        </feed>"""
        items = parse_feed_xml(atom)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], "https://example.com/posts/1")
        self.assertEqual(items[0]["canonical_origin_url"], "https://origin.example.org/p/1")

        with self.assertRaises(SourceUnavailableError):
            parse_feed_xml("<!DOCTYPE html><html><body>Access Denied</body></html>")
        with self.assertRaises(InputInvalidError):
            parse_feed_xml("<rss><unclosed></rss>")


class HotboardTests(unittest.TestCase):
    def test_parse_hotboard_shapes_and_boundaries(self) -> None:
        payload = {
            "code": 200,
            "data": {
                "list": [
                    {
                        "title": "国产大模型发布",
                        "url": "https://www.36kr.com/p/100?utm_source=hot",
                        "hot": "12.5万",
                        "timestamp": 1765422000000,
                    },
                    {
                        "title": "国产大模型发布（重复链接）",
                        "url": "http://m.36kr.com/p/100",
                        "hot": "99万",
                    },
                    {
                        "title": "无热度字段条目",
                        "url": "https://www.36kr.com/p/101",
                    },
                ]
            },
        }
        items = parse_hotboard_payload(payload)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["hot_value"], 125000.0)
        self.assertEqual(items[0]["rank_pos"], 1)
        self.assertIsNotNone(items[0]["published_at"])
        self.assertIsNone(items[1]["hot_value"])  # never fallback to 0

        # Valid empty board
        self.assertEqual(parse_hotboard_payload({"code": 200, "data": []}), [])
        # NewsNow cache status is allowed
        self.assertEqual(
            len(parse_hotboard_payload({"status": "cache", "items": [{"title": "缓存榜", "url": "https://a.com/1"}]})),
            1,
        )

        # Business error -> SourceUnavailableError
        with self.assertRaises(SourceUnavailableError):
            parse_hotboard_payload({"code": 500, "msg": "upstream failed", "data": []})
        with self.assertRaises(SourceUnavailableError):
            parse_hotboard_payload({"success": False, "message": "rate limited"})

        # Unrecognized shape or invalid rows -> InputInvalidError
        with self.assertRaises(InputInvalidError):
            parse_hotboard_payload({"hello": "world"})
        with self.assertRaises(InputInvalidError):
            parse_hotboard_payload({"data": [{"foo": "bar"}]})

        # Item key fallback when no URL
        self.assertTrue(hotboard_item_key("", "纯标题词条").startswith("hb:"))


class VelocityResonanceAuthorityTests(unittest.TestCase):
    def test_compute_rank_velocity(self) -> None:
        now = parse_as_of("2026-12-11T04:00:00Z")

        # Rising 10 ranks within 30 min -> 50.0
        v_rise = compute_rank_velocity(
            [("2026-12-11T03:35:00Z", 15), ("2026-12-11T03:55:00Z", 5)],
            now=now,
            window_minutes=30,
        )
        self.assertEqual(v_rise["score"], 50.0)
        self.assertEqual(v_rise["rank_delta"], 10)
        self.assertFalse(v_rise["is_new_entry"])

        # First entry within window -> 30.0
        v_new = compute_rank_velocity([("2026-12-11T03:50:00Z", 8)], now=now, window_minutes=30)
        self.assertEqual(v_new["score"], 30.0)
        self.assertTrue(v_new["is_new_entry"])

        # Earlier snapshot exists but outside 30-min window -> 0.0 (no baseline)
        v_gap = compute_rank_velocity(
            [("2026-12-11T02:00:00Z", 25), ("2026-12-11T03:55:00Z", 2)],
            now=now,
            window_minutes=30,
        )
        self.assertEqual(v_gap["score"], 0.0)
        self.assertFalse(v_gap["is_new_entry"])

        # Latest snapshot itself is stale (> 30 min ago) -> 0.0
        v_stale = compute_rank_velocity([("2026-12-11T03:00:00Z", 1)], now=now, window_minutes=30)
        self.assertEqual(v_stale["score"], 0.0)

        with self.assertRaises(InputInvalidError):
            compute_rank_velocity([], now=now, window_minutes=0)

    def test_cross_platform_resonance_and_combined_heat(self) -> None:
        tokens = tokenize_title("国产大模型推理框架正式开源")
        self.assertIn("国产", tokens)
        self.assertIn("模型", tokens)

        res = compute_cross_platform_resonance(
            [
                {"id": 1, "title": "国产大模型开源推理框架发布", "platform": "36kr.com", "source_name": "36氪"},
                # Same platform mirror must NOT inflate platform count
                {"id": 2, "title": "国产大模型开源推理框架发布", "platform": "36kr.com", "source_name": "36氪镜像"},
                {"id": 3, "title": "国产大模型开源推理框架登顶趋势榜", "platform": "zhihu.com", "source_name": "知乎"},
                {"id": 4, "title": "完全无关的体育赛事快讯", "platform": "weibo.com", "source_name": "微博"},
            ]
        )
        self.assertEqual(res[1]["platform_count"], 2)
        self.assertEqual(res[1]["score"], 40.0)
        self.assertEqual(res[4]["platform_count"], 1)
        self.assertEqual(res[4]["score"], 0.0)
        self.assertEqual(combined_heat_score(50.0, 40.0), 46.0)

    def test_resolve_publications_and_evaluate_authority(self) -> None:
        # Same original article coming through two feeds -> counts as 1 mainstream publication
        dup_records = [
            {
                "id": 1,
                "url": "https://www.reuters.com/world/a?utm_source=rss",
                "authority_tier": "mainstream",
                "source_name": "Reuters",
            },
            {
                "id": 2,
                "url": "https://m.reuters.com/world/a",
                "authority_tier": "mainstream",
                "source_name": "Reuters Mirror",
            },
        ]
        pubs = resolve_publications(dup_records)
        self.assertEqual(len(pubs), 1)
        verdict_single = evaluate_authority(dup_records)
        self.assertEqual(verdict_single["state"], "mainstream_only")
        self.assertTrue(verdict_single["requires_authority"])

        # Explicit reprint of an official article does NOT add a second publication
        reprint_records = [
            {
                "id": 10,
                "url": "https://www.xinhuanet.com/politics/2026-12-11/c_1.htm",
                "authority_tier": "official",
                "source_name": "新华社",
            },
            {
                "id": 11,
                "url": "https://weibo.com/123/repost",
                "authority_tier": "aggregator",
                "source_name": "微博热搜",
                "is_reprint": True,
                "reprint_of_id": 10,
            },
        ]
        verdict_official = evaluate_authority(reprint_records)
        self.assertEqual(verdict_official["state"], "authority_confirmed")
        self.assertEqual(verdict_official["publication_count"], 1)
        self.assertEqual(verdict_official["official_count"], 1)
        self.assertFalse(verdict_official["requires_authority"])

        # Two independent mainstream publishers -> authority_confirmed
        two_mainstream = [
            {"id": 20, "url": "https://www.reuters.com/tech/1", "authority_tier": "mainstream", "source_name": "Reuters"},
            {"id": 21, "url": "https://www.bbc.com/news/1", "authority_tier": "mainstream", "source_name": "BBC"},
        ]
        verdict_two = evaluate_authority(two_mainstream)
        self.assertEqual(verdict_two["state"], "authority_confirmed")
        self.assertEqual(verdict_two["mainstream_count"], 2)


if __name__ == "__main__":
    unittest.main()

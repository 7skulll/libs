import unittest
from datetime import date

from libs.core.errors import BudgetExceededError, InputInvalidError
from libs.draft_kit import recommend_open_slots
from libs.recon_kit import parse_feed
from libs.review_kit import (
    compute_cumulative_deltas,
    dimension_lift_table,
    engagement_rate,
    select_cohort_snapshot,
    split_top_group,
)


class FeedTests(unittest.TestCase):
    source = "https://example.com/news/feed.xml"

    def test_rss_items_include_links_ids_and_utc_dates(self):
        raw = b"""<rss><channel>
          <item><title> </title></item>
          <item><title>A &amp; B</title><guid isPermaLink="false">post-1</guid>
            <link>../posts/1</link><pubDate>Thu, 29 Oct 2026 10:00:00 +0800</pubDate></item>
          <item><title>Post 2</title><guid>https://example.com/posts/2</guid></item>
        </channel></rss>"""
        self.assertEqual(parse_feed(raw, self.source, limit=1), [{
            "id": "post-1",
            "title": "A & B",
            "url": "https://example.com/posts/1",
            "published_at": "2026-10-29T02:00:00Z",
        }])
        self.assertEqual(parse_feed(raw, self.source)[1]["url"], "https://example.com/posts/2")
        self.assertEqual(parse_feed(raw, self.source, limit=0), [])

    def test_atom_resolves_alternate_links_with_nested_bases(self):
        raw = b"""<feed xmlns="http://www.w3.org/2005/Atom" xml:base="/blog/">
          <entry xml:base="posts/"><title>Example</title><id>tag:example.com,2026:1</id>
            <link rel="self" href="api/1"/>
            <link href="javascript:noop"/>
            <link xml:base="2026/" href="1"/>
            <updated>2026-10-29T02:00:00</updated>
          </entry>
        </feed>"""
        item, = parse_feed(raw, self.source)
        self.assertEqual(item["url"], "https://example.com/blog/posts/2026/1")
        self.assertIsNone(item["published_at"])

    def test_optional_metadata_preserves_summary_and_comment_count(self):
        raw = b"""<rss xmlns:slash="http://purl.org/rss/1.0/modules/slash/"><channel>
          <item><title>Post</title><description><![CDATA[<p>Feed summary</p>]]></description>
            <slash:comments>42</slash:comments></item>
        </channel></rss>"""
        item, = parse_feed(raw, self.source, include_metadata=True)
        self.assertEqual(item["summary"], "Feed summary")
        self.assertEqual(item["heat_text"], "42 comments")
        self.assertNotIn("summary", parse_feed(raw, self.source)[0])

    def test_rdf_reads_dublin_core_date_and_identifier(self):
        raw = b"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
          xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
          <channel/><item rdf:about="post-1"><title>Example</title>
            <dc:date>2026-10-29T02:00:00Z</dc:date></item></rdf:RDF>"""
        item, = parse_feed(raw, self.source)
        self.assertEqual(item["id"], "post-1")
        self.assertEqual(item["published_at"], "2026-10-29T02:00:00Z")
        self.assertEqual(item["url"], "")

    def test_rejects_invalid_input_and_bounds_xml(self):
        for raw in (b"<rss>", b"<html/>", "<!DOCTYPE rss><rss/>".encode("utf-16")):
            with self.subTest(raw=raw), self.assertRaises(InputInvalidError):
                parse_feed(raw, self.source)
        with self.assertRaises(InputInvalidError):
            parse_feed(b"<rss><channel/></rss>", self.source, limit=1.5)
        with self.assertRaises(BudgetExceededError):
            parse_feed(b"x" * (2 * 1024 * 1024 + 1), self.source)
        with self.assertRaises(BudgetExceededError):
            parse_feed(b"<x>" * 34 + b"</x>" * 34, self.source)


class PlanningAndReviewTests(unittest.TestCase):
    def test_occupied_dates_and_zero_limit(self):
        anchor = date(2026, 12, 11)
        items = [{"platform": "zhihu", "date": "2026-12-12T09:00:00+08:00", "status": "scheduled"}]
        self.assertEqual(recommend_open_slots(items, ["zhihu"], anchor, window_days=2),
                         [{"platform": "zhihu", "date": "2026-12-13"}])
        self.assertEqual(recommend_open_slots(items, ["zhihu"], anchor, max_slots_per_platform=0), [])

    def test_calendar_window_can_include_anchor_and_return_every_slot(self):
        anchor = date(2026, 12, 11)
        slots = recommend_open_slots([], ["zhihu"], anchor, 5, None, include_anchor=True)
        self.assertEqual([slot["date"] for slot in slots], [
            "2026-12-11", "2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15",
        ])
        self.assertEqual(len(recommend_open_slots([], ["zhihu"], anchor, 5)), 3)

    def test_nearest_top_count_and_input_order_at_tie(self):
        records = [{"id": str(i), "_score": 100} for i in range(10, 0, -1)]
        top, normal, threshold = split_top_group(
            records, 0.25, rounding="nearest", preserve_input_ties=True
        )
        self.assertEqual([record["id"] for record in top], ["10", "9"])
        self.assertEqual((len(normal), threshold), (8, 100.0))
        self.assertEqual(len(split_top_group(records, 0.25)[0]), 3)

    def test_engagement_rate_units_and_missing_data(self):
        self.assertEqual(engagement_rate(25, 1000), 0.025)
        self.assertEqual(engagement_rate(25, 1000, as_percent=True), 2.5)
        self.assertEqual(engagement_rate(0, 1000), 0)
        for numerator, denominator in ((25, 0), (None, 1000), (-1, 1000), (1, float("inf"))):
            with self.subTest(numerator=numerator, denominator=denominator):
                self.assertIsNone(engagement_rate(numerator, denominator))

    def test_duplicate_labels_cannot_satisfy_minimum_sample_size(self):
        records = [{"id": "p1", "_score": 10, "tags": ["A", " A "]}]
        self.assertEqual(dimension_lift_table(records, ["tags"], {"p1"}), [])
        records.append({"id": "p2", "_score": 30, "tags": ["A"]})
        row, = dimension_lift_table(records, ["tags"], {"p1"})
        self.assertEqual((row["sample_size"], row["top_hit_count"], row["mean_score"]), (2, 1, 20))

    def test_compute_cumulative_deltas_detects_rollbacks_and_groups_series(self):
        snapshots = [
            {
                "snapshot_id": "s2",
                "source": "api",
                "observed_at": "2026-12-02T00:00:00Z",
                "metrics": {"views": 150, "likes": 12},
            },
            {
                "snapshot_id": "s1",
                "source": "api",
                "observed_at": "2026-12-01T00:00:00Z",
                "metrics": {"views": 100, "likes": 15},
            },
            {
                "snapshot_id": "s3",
                "source": "csv",
                "observed_at": "2026-12-01T00:00:00Z",
                "metrics": {"views": 80, "likes": None},
            },
            {
                "snapshot_id": "s4",
                "source": "csv",
                "observed_at": "2026-12-02T00:00:00Z",
                "metrics": {"views": 120, "likes": 10},
            },
        ]
        intervals = compute_cumulative_deltas(
            snapshots,
            ["views", "likes"],
            group_keys=("source",),
        )
        self.assertEqual(len(intervals), 2)
        api_row, csv_row = intervals
        self.assertEqual(api_row["group"], {"source": "api"})
        self.assertEqual((api_row["from_id"], api_row["to_id"]), ("s1", "s2"))
        self.assertEqual(api_row["deltas"], {"views": 50, "likes": None})
        self.assertTrue(api_row["rollback_detected"])
        self.assertEqual(api_row["rollback_keys"], ["likes"])

        self.assertEqual(csv_row["group"], {"source": "csv"})
        self.assertEqual(csv_row["deltas"], {"views": 40, "likes": None})
        self.assertFalse(csv_row["rollback_detected"])

        # Flat snapshots (metrics_key=None) and invalid empty metric_keys
        flat = [
            {"snapshot_id": "a", "observed_at": "2026-12-01T00:00:00Z", "views": 10},
            {"snapshot_id": "b", "observed_at": "2026-12-01T06:00:00Z", "views": 25},
        ]
        self.assertEqual(
            compute_cumulative_deltas(flat, ["views"], metrics_key=None)[0]["deltas"],
            {"views": 15},
        )
        with self.assertRaises(InputInvalidError):
            compute_cumulative_deltas(flat, [])

    def test_select_cohort_snapshot_rejects_early_and_respects_priority(self):
        published_at = "2026-12-01T00:00:00Z"
        snapshots = [
            {"snapshot_id": "early", "source": "api", "observed_at": "2026-12-01T23:59:00Z", "metrics": {"views": 50}},
            {"snapshot_id": "d1_csv", "source": "csv", "observed_at": "2026-12-02T00:10:00Z", "metrics": {"views": 100}},
            {"snapshot_id": "d1_api_incomplete", "source": "api", "observed_at": "2026-12-02T00:30:00Z", "metrics": {}},
            {"snapshot_id": "d1_api_ok", "source": "api", "observed_at": "2026-12-02T01:00:00Z", "metrics": {"views": 120}},
            {"snapshot_id": "late", "source": "api", "observed_at": "2026-12-02T10:00:00Z", "metrics": {"views": 200}},
        ]
        # Respects source_priority ("api" > "csv") and predicate (views present)
        chosen = select_cohort_snapshot(
            published_at,
            snapshots,
            target_hours=24,
            tolerance_hours=6,
            source_priority=["api", "csv"],
            predicate=lambda s: s["metrics"].get("views") is not None,
        )
        self.assertIsNotNone(chosen)
        assert chosen is not None
        self.assertEqual(chosen["snapshot_id"], "d1_api_ok")

        # Without source_priority, picks earliest qualifying snapshot at/after 24h
        earliest = select_cohort_snapshot(
            published_at,
            snapshots,
            target_hours=24,
            tolerance_hours=6,
            predicate=lambda s: s["metrics"].get("views") is not None,
        )
        assert earliest is not None
        self.assertEqual(earliest["snapshot_id"], "d1_csv")

        # Only early snapshot available -> must return None
        self.assertIsNone(
            select_cohort_snapshot(published_at, [snapshots[0]], target_hours=24, tolerance_hours=6)
        )
        with self.assertRaises(InputInvalidError):
            select_cohort_snapshot(published_at, snapshots, target_hours=-1, tolerance_hours=6)

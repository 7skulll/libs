"""Unit tests for libs.core JSONL, ContentCache, and BudgetLedger."""
from __future__ import annotations

import pathlib
import tempfile
import unittest
from datetime import datetime, timezone

from libs.core import (
    BudgetExceededError,
    BudgetLedger,
    ContentCache,
    InputInvalidError,
    append_jsonl,
    cache_key,
    format_utc,
    in_time_window,
    parse_datetime_to_utc,
    read_jsonl,
    resolve_time_window,
)


class CoreExtrasTests(unittest.TestCase):
    def test_append_and_read_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "events.jsonl"
            self.assertEqual(read_jsonl(p), [])
            append_jsonl(p, {"event": "start", "step": 1})
            append_jsonl(p, {"event": "done", "step": 2})
            rows = read_jsonl(p)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["event"], "start")
            self.assertEqual(rows[1]["step"], 2)

            with self.assertRaises(InputInvalidError):
                append_jsonl(p, "not-a-dict")  # type: ignore[arg-type]

    def test_content_cache_put_get_and_evict(self) -> None:
        k1 = cache_key("frame", {"src": "a.mp4", "sec": 1.5})
        k2 = cache_key("frame", {"sec": 1.5, "src": "a.mp4"})
        self.assertEqual(k1, k2)
        self.assertTrue(k1.startswith("cache_"))

        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            f1 = root / "a.bin"
            f2 = root / "b.bin"
            f1.write_bytes(b"x" * 100)
            f2.write_bytes(b"y" * 100)

            cache = ContentCache(root / "cache", max_total_bytes=150)
            key_a = cache_key("demo", "a")
            key_b = cache_key("demo", "b")

            cache.put(key_a, f1, metadata={"tag": "a"})
            hit = cache.get(key_a)
            self.assertIsNotNone(hit)
            assert hit is not None
            self.assertEqual(hit["size_bytes"], 100)

            # Putting key_b (100B) exceeds 150B limit -> evicts key_a
            cache.put(key_b, f2, metadata={"tag": "b"})
            self.assertIsNone(cache.get(key_a))
            self.assertIsNotNone(cache.get(key_b))
            self.assertEqual(cache.stats()["entry_count"], 1)

    def test_budget_ledger_reserve_reconcile_release_and_persist(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_path = pathlib.Path(td) / "budget.json"
            ledger = BudgetLedger(limit_usd=10.0, approval_threshold_usd=5.0, log_path=log_path)

            # Exceeding approval threshold without approval fails
            with self.assertRaises(BudgetExceededError):
                ledger.reserve("veo", 6.0)

            # Approved reservation succeeds
            r1 = ledger.reserve("veo", 6.0, approved=True, timestamp="2026-12-11T00:00:00Z")
            self.assertEqual(ledger.summary()["reserved_usd"], 6.0)
            self.assertEqual(ledger.summary()["remaining_usd"], 4.0)

            # Exceeding total remaining budget fails
            with self.assertRaises(BudgetExceededError):
                ledger.reserve("tts", 4.5)

            # Reconcile r1 at lower actual cost frees budget
            ledger.reconcile(r1["reservation_id"], 3.5, timestamp="2026-12-11T00:01:00Z")
            self.assertEqual(ledger.summary()["settled_usd"], 3.5)
            self.assertEqual(ledger.summary()["remaining_usd"], 6.5)

            # Reserve and release
            r2 = ledger.reserve("tts", 2.0, timestamp="2026-12-11T00:02:00Z")
            ledger.release(r2["reservation_id"], reason="cancelled", timestamp="2026-12-11T00:03:00Z")
            self.assertEqual(ledger.summary()["committed_usd"], 3.5)

            # Reload from persisted log
            reloaded = BudgetLedger(limit_usd=10.0, approval_threshold_usd=5.0, log_path=log_path)
            self.assertEqual(reloaded.summary()["settled_usd"], 3.5)
            self.assertEqual(reloaded.summary()["entry_count"], 2)

    def test_parse_datetime_to_utc_and_half_open_time_window(self) -> None:
        # Aware timestamps convert directly without needing default_tz
        self.assertEqual(
            format_utc(parse_datetime_to_utc("2026-12-01T08:00:00+08:00")),
            "2026-12-01T00:00:00Z",
        )
        self.assertEqual(
            format_utc(parse_datetime_to_utc("2026-12-01T00:00:00Z")),
            "2026-12-01T00:00:00Z",
        )
        # Common local formats with explicit default_tz
        self.assertEqual(
            format_utc(parse_datetime_to_utc("2026/12/01 08:30", default_tz="Asia/Shanghai")),
            "2026-12-01T00:30:00Z",
        )
        # Naive datetime without default_tz must fail explicitly
        with self.assertRaises(InputInvalidError):
            parse_datetime_to_utc("2026-12-01 08:30:00")
        with self.assertRaises(InputInvalidError):
            parse_datetime_to_utc(datetime(2026, 12, 1, 8, 30))
        with self.assertRaises(InputInvalidError):
            parse_datetime_to_utc("2026-12-01 08:30:00", default_tz="Mars/Olympus")
        with self.assertRaises(InputInvalidError):
            parse_datetime_to_utc("")

        # Half-open [start, end) window in Asia/Shanghai
        start_utc, end_utc = resolve_time_window("2026-12-01", "2026-12-08", tz="Asia/Shanghai")
        self.assertEqual(format_utc(start_utc), "2026-11-30T16:00:00Z")
        self.assertEqual(format_utc(end_utc), "2026-12-07T16:00:00Z")

        # Start boundary included, end boundary excluded
        self.assertTrue(
            in_time_window("2026-11-30T16:00:00Z", "2026-12-01", "2026-12-08", tz="Asia/Shanghai")
        )
        self.assertFalse(
            in_time_window("2026-11-30T15:59:59Z", "2026-12-01", "2026-12-08", tz="Asia/Shanghai")
        )
        self.assertFalse(
            in_time_window("2026-12-07T16:00:00Z", "2026-12-01", "2026-12-08", tz="Asia/Shanghai")
        )
        self.assertTrue(
            in_time_window(
                datetime(2026, 12, 7, 15, 59, 59, tzinfo=timezone.utc),
                "2026-12-01",
                "2026-12-08",
                tz="Asia/Shanghai",
            )
        )
        # Empty window [t, t) is valid and always False; inverted window raises
        self.assertFalse(in_time_window("2026-12-01", "2026-12-01", "2026-12-01", tz="UTC"))
        with self.assertRaises(InputInvalidError):
            resolve_time_window("2026-12-08", "2026-12-01", tz="Asia/Shanghai")


if __name__ == "__main__":
    unittest.main()

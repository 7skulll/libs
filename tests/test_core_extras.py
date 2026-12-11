"""Unit tests for libs.core JSONL, ContentCache, and BudgetLedger."""
from __future__ import annotations

import pathlib
import tempfile
import unittest

from libs.core import (
    BudgetExceededError,
    BudgetLedger,
    ContentCache,
    InputInvalidError,
    append_jsonl,
    cache_key,
    read_jsonl,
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

    def test_content_cache_inline_data_and_file_reads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            cache = ContentCache(root / "cache")
            payload = b"\x00\xff"
            blob = cache.put_bytes("blob", payload, metadata={"kind": "image"})
            self.assertEqual(cache.get("blob"), blob)
            self.assertEqual(cache.get_bytes("blob"), payload)
            cache.put_bytes("empty", b"")
            self.assertEqual(cache.get_bytes("empty"), b"")
            self.assertIsNone(cache.get_bytes("missing"))

            document = {"title": "简报", "leads": [{"id": "a", "score": 3}]}
            cache.put_json("brief", document)
            self.assertEqual(cache.get_json("brief"), document)
            with self.assertRaises(InputInvalidError):
                cache.put_json("brief", {"raw": payload})
            self.assertEqual(cache.get_json("brief"), document)

            source = root / "null.json"
            source.write_text("null", encoding="utf-8")
            entry = cache.put("json-file", source)
            self.assertEqual(pathlib.Path(entry["path"]).name, source.name)
            self.assertIsNone(cache.get_json("json-file", default="miss"))
            self.assertEqual(cache.get_json("missing", default="miss"), "miss")
            with self.assertRaises(InputInvalidError):
                cache.get_json("blob")

    def test_content_cache_inline_writes_share_capacity_with_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            cache = ContentCache(root / "cache", max_total_bytes=3)
            source = root / "old.bin"
            source.write_bytes(b"old")
            cache.put("file", source)
            cache.put_json("inline", [1])
            self.assertIsNone(cache.get("file"))
            self.assertEqual(cache.get_json("inline"), [1])
            self.assertEqual(cache.stats(), {"entry_count": 1, "total_bytes": 3})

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


if __name__ == "__main__":
    unittest.main()

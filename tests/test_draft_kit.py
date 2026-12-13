from __future__ import annotations

from datetime import date
import pytest

from libs.core.errors import InputInvalidError
from libs.draft_kit import (
    PublishQueue,
    lunar_festival_date,
    lunar_to_solar,
    solar_to_lunar,
)


def test_lunar_solar_known_anchors():
    assert lunar_to_solar(2025, 1, 1) == date(2025, 1, 29)
    assert lunar_to_solar(2023, 2, 1, is_leap=True) == date(2023, 3, 22)
    assert solar_to_lunar(date(2025, 10, 6)) == (2025, 8, 15, False)
    assert solar_to_lunar(date(2023, 3, 22)) == (2023, 2, 1, True)

    assert lunar_festival_date("春节", 2025) == date(2025, 1, 29)
    assert lunar_festival_date("除夕", 2025) == date(2025, 1, 28)
    assert lunar_festival_date("中秋", 2025) == date(2025, 10, 6)
    assert lunar_festival_date("端午", 2026) == date(2026, 6, 19)


def test_lunar_validation():
    with pytest.raises(InputInvalidError):
        lunar_to_solar(1899, 1, 1)
    with pytest.raises(InputInvalidError):
        lunar_to_solar(2025, 2, 1, is_leap=True)
    with pytest.raises(InputInvalidError):
        lunar_festival_date("不存在节", 2025)


def test_publish_queue_lifecycle(tmp_path):
    q = PublishQueue(tmp_path / "queue.json")
    a = q.add("2026-12-11 09:00", "zhihu", "outputs/a/post.md", title="A")
    b = q.add("2026-12-12 18:30", "xhs", "outputs/b/post.md", title="B")
    assert a["id"] == 1 and b["id"] == 2

    due = q.due_items("2026-12-11 10:00")
    assert [it["id"] for it in due] == [1]

    updated = q.mark(1, "done", note="published ok")
    assert updated["status"] == "done"
    assert q.due_items("2026-12-11 10:00") == []
    assert [it["id"] for it in q.list_items(platform="xhs")] == [2]

    with pytest.raises(InputInvalidError):
        q.mark(999, "done")
    with pytest.raises(InputInvalidError):
        q.mark(1, "invalid_status")
    with pytest.raises(InputInvalidError):
        q.add("bad-date", "zhihu", "x")

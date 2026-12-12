"""libs/core/budget.py — 外部调用预算预留与对账账本（仅依赖标准库与 libs.core）。

支持「估价预留（reserve）→ 实际对账（reconcile）或释放（release）」三段式成本控制，
防止多步骤 Agent 工作流在调用付费 API 或重计算工具时超出预算。
"""
from __future__ import annotations

import pathlib
import uuid
from typing import Any, Literal, TypedDict

from libs.core.errors import BudgetExceededError, InputInvalidError
from libs.core.io import read_json, write_json
from libs.core.text import format_utc, parse_as_of


class BudgetReservation(TypedDict):
    """`reserve()` 返回的在途预留快照。"""

    reservation_id: str
    tool_name: str
    status: Literal["reserved"]
    estimated_usd: float
    actual_usd: None
    created_at: str
    updated_at: str
    metadata: dict[str, Any]


class BudgetSummary(TypedDict):
    """账本快照，金额以美元计。"""

    limit_usd: float | None
    settled_usd: float
    reserved_usd: float
    committed_usd: float
    remaining_usd: float | None
    entry_count: int


class BudgetLedger:
    """确定性预算账本，支持上限拦截、单笔审批阈值检查与可选 JSON 持久化。

    输入：
      - ``limit_usd``：总预算上限（美元，``None`` 表示不设上限）；
      - ``approval_threshold_usd``：单笔需要人工确认的阈值（可选）；
      - ``log_path``：可选持久化 JSON 路径，传入后每次变更原子落盘。
    副作用：仅在传入 ``log_path`` 时读写该文件。
    """

    def __init__(
        self,
        *,
        limit_usd: float | None = None,
        approval_threshold_usd: float | None = None,
        log_path: pathlib.Path | str | None = None,
    ) -> None:
        if limit_usd is not None and float(limit_usd) < 0:
            raise InputInvalidError("limit_usd must be >= 0")
        if approval_threshold_usd is not None and float(approval_threshold_usd) < 0:
            raise InputInvalidError("approval_threshold_usd must be >= 0")
        self.limit_usd = float(limit_usd) if limit_usd is not None else None
        self.approval_threshold_usd = (
            float(approval_threshold_usd) if approval_threshold_usd is not None else None
        )
        self.log_path = pathlib.Path(log_path).expanduser().resolve() if log_path is not None else None
        self._entries: dict[str, dict[str, Any]] = {}
        if self.log_path is not None and self.log_path.is_file():
            raw = read_json(self.log_path)
            for item in raw.get("entries") or []:
                if isinstance(item, dict) and item.get("reservation_id"):
                    self._entries[str(item["reservation_id"])] = dict(item)

    def _persist(self) -> None:
        if self.log_path is None:
            return
        write_json(
            self.log_path,
            {
                "limit_usd": self.limit_usd,
                "approval_threshold_usd": self.approval_threshold_usd,
                "summary": self.summary(),
                "entries": list(self._entries.values()),
            },
        )

    def summary(self) -> BudgetSummary:
        """返回当前已结算金额、在途预留金额、总占用与剩余预算。"""
        settled = 0.0
        reserved = 0.0
        for item in self._entries.values():
            status = item.get("status")
            if status == "settled":
                settled += float(item.get("actual_usd") or 0.0)
            elif status == "reserved":
                reserved += float(item.get("estimated_usd") or 0.0)
        committed = settled + reserved
        remaining = None if self.limit_usd is None else round(self.limit_usd - committed, 6)
        return {
            "limit_usd": self.limit_usd,
            "settled_usd": round(settled, 6),
            "reserved_usd": round(reserved, 6),
            "committed_usd": round(committed, 6),
            "remaining_usd": remaining,
            "entry_count": len(self._entries),
        }

    def reserve(
        self,
        tool_name: str,
        estimated_usd: float,
        *,
        approved: bool = False,
        metadata: dict[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> BudgetReservation:
        """为一次外部调用预留预算。

        输入：``tool_name`` 非空；``estimated_usd >= 0``；``approved`` 表示高额调用是否已获审批。
        输出：``BudgetReservation`` 字典。用 ``reservation_id`` 结算或释放；
        ``status`` 为 ``"reserved"``，``actual_usd`` 为 ``None``。
        失败：超总预算或超审批阈值且未审批时抛出 ``BudgetExceededError``。
        """
        name = str(tool_name or "").strip()
        if not name:
            raise InputInvalidError("tool_name must not be empty")
        est = float(estimated_usd)
        if est < 0:
            raise InputInvalidError("estimated_usd must be >= 0")

        if (
            self.approval_threshold_usd is not None
            and est > self.approval_threshold_usd
            and not approved
        ):
            raise BudgetExceededError(
                f"tool={name} estimated_usd={est:.4f} exceeds approval_threshold_usd={self.approval_threshold_usd:.4f}"
            )

        snap = self.summary()
        committed = float(snap["committed_usd"] or 0.0)
        if self.limit_usd is not None and committed + est > self.limit_usd + 1e-9:
            raise BudgetExceededError(
                f"tool={name} estimated_usd={est:.4f} exceeds remaining budget "
                f"(committed={committed:.4f}, limit={self.limit_usd:.4f})"
            )

        res_id = f"res_{uuid.uuid4().hex[:12]}"
        ts = format_utc(parse_as_of(timestamp)) if timestamp else format_utc(parse_as_of(None))
        entry: BudgetReservation = {
            "reservation_id": res_id,
            "tool_name": name,
            "status": "reserved",
            "estimated_usd": round(est, 6),
            "actual_usd": None,
            "created_at": ts,
            "updated_at": ts,
            "metadata": dict(metadata or {}),
        }
        self._entries[res_id] = dict(entry)
        self._persist()
        return entry

    def reconcile(
        self,
        reservation_id: str,
        actual_usd: float,
        *,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        """按实际产生费用结算一笔在途预留。"""
        entry = self._entries.get(reservation_id)
        if entry is None:
            raise InputInvalidError(f"unknown reservation_id: {reservation_id}")
        if entry["status"] != "reserved":
            raise InputInvalidError(f"reservation {reservation_id} is already {entry['status']}")
        actual = float(actual_usd)
        if actual < 0:
            raise InputInvalidError("actual_usd must be >= 0")

        ts = format_utc(parse_as_of(timestamp)) if timestamp else format_utc(parse_as_of(None))
        entry["status"] = "settled"
        entry["actual_usd"] = round(actual, 6)
        entry["updated_at"] = ts
        self._persist()
        return dict(entry)

    def release(
        self,
        reservation_id: str,
        *,
        reason: str = "",
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        """释放未执行或失败回滚的预留金额。"""
        entry = self._entries.get(reservation_id)
        if entry is None:
            raise InputInvalidError(f"unknown reservation_id: {reservation_id}")
        if entry["status"] != "reserved":
            raise InputInvalidError(f"reservation {reservation_id} is already {entry['status']}")

        ts = format_utc(parse_as_of(timestamp)) if timestamp else format_utc(parse_as_of(None))
        entry["status"] = "released"
        entry["actual_usd"] = 0.0
        entry["release_reason"] = str(reason or "").strip()
        entry["updated_at"] = ts
        self._persist()
        return dict(entry)

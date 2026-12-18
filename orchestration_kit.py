"""libs/orchestration_kit.py — 多 Agent 与长程运行 Agent 编排原语（仅依赖标准库/libs.core，Worktree 操作需要 git）。

提供：
1. 任务 DAG 校验与跨 Session 租约账本（validate_task_dag / find_ready_tasks / TaskLedger）；
2. 不可变事件事实日志与步级幂等缓存（EventLog / step_key / StepMemo）；
3. 干净交接信封与决策门禁（build_dispatch_envelope / build_worker_result / DecisionStore）；
4. Git Worktree 物理隔离生命周期管理（create_task_worktree / inspect_worktree_state / remove_task_worktree）。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
import copy
import errno
import fnmatch
import hashlib
import heapq
import json
import math
import os
import pathlib
import re
import stat
import subprocess
import tempfile
from threading import Lock
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Literal, Sequence

from libs.core.cache import cache_key
from libs.core.errors import ContractViolationError, InputInvalidError, SourceUnavailableError
from libs.core.io import append_jsonl, read_json, read_jsonl, write_json
from libs.core.text import format_utc, parse_as_of, parse_datetime_to_utc

TASK_STATUSES = frozenset({"pending", "in_progress", "waiting_decision", "done", "failed", "blocked"})
WORKER_RESULT_STATUSES = frozenset({"done", "failed", "blocked", "waiting_decision"})
DISPATCH_MODES = frozenset({"read_only", "read_write"})

_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_EVENT_STATUS_MAP: dict[str, str] = {
    "task_claimed": "in_progress",
    "task_completed": "done",
    "task_failed": "failed",
    "task_blocked": "blocked",
    "task_reclaimed": "pending",
    "decision_opened": "waiting_decision",
    "decision_resolved": "pending",
}


def _resolve_now(now: str | datetime | None) -> datetime:
    if now is None:
        return parse_as_of(None)
    if isinstance(now, datetime):
        return parse_datetime_to_utc(now, default_tz="UTC")
    return parse_as_of(now)


def _validate_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InputInvalidError(f"{field} must be a non-empty string, got: {value!r}")
    return value.strip()


def _validate_safe_task_id(task_id: str) -> str:
    cleaned = _validate_non_empty_str(task_id, "task_id")
    if ".." in cleaned or not _SAFE_TASK_ID_RE.match(cleaned):
        raise InputInvalidError(
            f"task_id must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$ without '..', got: {task_id!r}"
        )
    return cleaned


# ---------------------------------------------------------------------------
# 1. Task DAG & Cross-Session Lease Ledger
# ---------------------------------------------------------------------------


def validate_task_dag(tasks: Sequence[dict[str, Any]]) -> list[str]:
    """校验任务 DAG 的节点唯一性、依赖完整性与无环性，返回确定性拓扑排序。

    输入：任务字典序列，每项需含非空字符串 ``task_id`` 及可选字符串列表 ``depends_on``。
    输出：按确定性字典序打破平局的拓扑排序 ``task_id`` 列表。
    失败：字段缺失/重复 ID 抛 ``InputInvalidError``；依赖缺失或存在循环依赖抛 ``ContractViolationError``。
    副作用：无（纯计算，不修改输入）。
    """
    adj: dict[str, list[str]] = {}
    in_degree: dict[str, int] = {}
    deps_map: dict[str, list[str]] = {}

    for idx, item in enumerate(tasks):
        if not isinstance(item, dict):
            raise InputInvalidError(f"tasks[{idx}] must be a dict")
        tid = _validate_non_empty_str(item.get("task_id"), f"tasks[{idx}].task_id")
        if tid in deps_map:
            raise InputInvalidError(f"Duplicate task_id in DAG: {tid!r}")
        raw_deps = item.get("depends_on") or ()
        if isinstance(raw_deps, (str, bytes)) or not isinstance(raw_deps, Sequence):
            raise InputInvalidError(f"tasks[{idx}].depends_on must be a sequence of task IDs")
        deps = [_validate_non_empty_str(d, f"tasks[{idx}].depends_on") for d in raw_deps]
        deps_map[tid] = list(dict.fromkeys(deps))
        adj[tid] = []
        in_degree[tid] = 0

    for tid, deps in deps_map.items():
        for dep in deps:
            if dep not in deps_map:
                raise ContractViolationError(f"Task {tid!r} depends on unknown task {dep!r}")
            if dep == tid:
                raise ContractViolationError(f"Task {tid!r} cannot depend on itself")
            adj[dep].append(tid)
            in_degree[tid] += 1

    heap = [tid for tid, deg in in_degree.items() if deg == 0]
    heapq.heapify(heap)
    order: list[str] = []

    while heap:
        curr = heapq.heappop(heap)
        order.append(curr)
        for nxt in sorted(adj[curr]):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                heapq.heappush(heap, nxt)

    if len(order) != len(deps_map):
        remaining = sorted(tid for tid, deg in in_degree.items() if deg > 0)
        raise ContractViolationError(f"Cycle detected in task DAG involving: {remaining}")
    return order


def find_ready_tasks(
    tasks: Sequence[dict[str, Any]],
    statuses: dict[str, str],
) -> list[str]:
    """根据当前状态计算所有前置依赖已 ``done`` 且自身为 ``pending`` 的可并行任务。

    输入：合法任务 DAG 序列与 ``task_id -> status`` 映射（缺省视为 ``"pending"``）。
    输出：按确定性顺序排列的可执行 ``task_id`` 列表。
    失败：DAG 非法抛 ``InputInvalidError`` / ``ContractViolationError``；未知状态抛 ``InputInvalidError``。
    副作用：无（纯计算）。
    """
    topo = validate_task_dag(tasks)
    deps_by_id = {
        str(t["task_id"]).strip(): [str(d).strip() for d in (t.get("depends_on") or ())]
        for t in tasks
    }
    for tid, st in statuses.items():
        if st not in TASK_STATUSES:
            raise InputInvalidError(f"Unsupported status {st!r} for task {tid!r}")

    ready: list[str] = []
    for tid in topo:
        st = statuses.get(tid, "pending")
        if st != "pending":
            continue
        if all(statuses.get(dep, "pending") == "done" for dep in deps_by_id[tid]):
            ready.append(tid)
    return ready


class TaskLedger:
    """跨 Session 任务 DAG 状态账本，支持租约认领、心跳续期、重试熔断与原子落盘。

    输入：
      - ``tasks``：任务 DAG 定义列表（新建账本时传入；从已有 ``state_path`` 恢复时可省略）；
      - ``state_path``：可选持久化 JSON 路径，传入后每次状态变更原子落盘。
    副作用：仅在传入 ``state_path`` 时读写该文件。
    """

    def __init__(
        self,
        tasks: Sequence[dict[str, Any]] | None = None,
        *,
        state_path: pathlib.Path | str | None = None,
    ) -> None:
        self.state_path = (
            pathlib.Path(state_path).expanduser().resolve() if state_path is not None else None
        )
        self._tasks: dict[str, dict[str, Any]] = {}
        self._records: dict[str, dict[str, Any]] = {}

        if self.state_path is not None and self.state_path.is_file():
            raw = read_json(self.state_path)
            for t in raw.get("tasks") or []:
                tid = _validate_non_empty_str(t.get("task_id"), "task_id")
                self._tasks[tid] = copy.deepcopy(t)
            for tid, rec in (raw.get("records") or {}).items():
                self._records[str(tid)] = copy.deepcopy(rec)

        if tasks is not None:
            validate_task_dag(tasks)
            for item in tasks:
                tid = str(item["task_id"]).strip()
                clean_task = copy.deepcopy(item)
                clean_task["task_id"] = tid
                clean_task["depends_on"] = list(
                    dict.fromkeys(str(d).strip() for d in (item.get("depends_on") or ()))
                )
                self._tasks[tid] = clean_task
                if tid not in self._records:
                    self._records[tid] = {
                        "task_id": tid,
                        "status": "pending",
                        "worker_id": None,
                        "dispatch_id": None,
                        "attempt": 0,
                        "failure_count": 0,
                        "lease_expires_at": None,
                        "pending_gate_id": None,
                        "result": None,
                        "errors": [],
                        "updated_at": None,
                    }
            validate_task_dag(list(self._tasks.values()))
            self._persist()
        elif self._tasks:
            validate_task_dag(list(self._tasks.values()))

    def _persist(self) -> None:
        if self.state_path is None:
            return
        write_json(
            self.state_path,
            {
                "tasks": [self._tasks[tid] for tid in sorted(self._tasks)],
                "records": {tid: self._records[tid] for tid in sorted(self._records)},
            },
        )

    def _require_record(self, task_id: str) -> dict[str, Any]:
        if task_id not in self._records:
            raise InputInvalidError(f"Unknown task_id: {task_id!r}")
        return self._records[task_id]

    def get_record(self, task_id: str) -> dict[str, Any]:
        """返回指定任务当前状态记录的深拷贝。"""
        return copy.deepcopy(self._require_record(task_id))

    def ready_tasks(self) -> list[str]:
        """返回当前可执行（前置依赖全 done 且自身 pending）的任务 ID 列表。"""
        statuses = {tid: rec["status"] for tid, rec in self._records.items()}
        return find_ready_tasks(list(self._tasks.values()), statuses)

    def claim(
        self,
        task_id: str,
        worker_id: str,
        *,
        lease_seconds: int = 1800,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """原子认领任务并签发 ``dispatch_id`` 与租约到期时间。

        允许认领 ``pending`` 且依赖已满足的任务，或租约已过期的 ``in_progress`` 任务。
        """
        rec = self._require_record(task_id)
        worker = _validate_non_empty_str(worker_id, "worker_id")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float)) or lease_seconds <= 0:
            raise InputInvalidError(f"lease_seconds must be > 0, got: {lease_seconds!r}")
        now_dt = _resolve_now(now)

        deps = self._tasks[task_id].get("depends_on") or ()
        unmet = [d for d in deps if self._records[d]["status"] != "done"]
        if unmet:
            raise ContractViolationError(f"Task {task_id!r} has unmet dependencies: {unmet}")

        if rec["status"] == "in_progress":
            exp = rec.get("lease_expires_at")
            if exp and parse_as_of(exp) > now_dt:
                raise ContractViolationError(
                    f"Task {task_id!r} is already claimed by {rec['worker_id']!r} until {exp}"
                )
        elif rec["status"] != "pending":
            raise ContractViolationError(
                f"Task {task_id!r} cannot be claimed from status {rec['status']!r}"
            )

        rec["status"] = "in_progress"
        rec["worker_id"] = worker
        rec["dispatch_id"] = f"disp_{uuid.uuid4().hex[:12]}"
        rec["attempt"] = int(rec.get("attempt", 0)) + 1
        rec["lease_expires_at"] = format_utc(now_dt + timedelta(seconds=float(lease_seconds)))
        rec["updated_at"] = format_utc(now_dt)
        self._persist()
        return copy.deepcopy(rec)

    def heartbeat(
        self,
        task_id: str,
        dispatch_id: str,
        *,
        lease_seconds: int = 1800,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """校验 ``dispatch_id`` 后续期在途任务租约。"""
        rec = self._require_record(task_id)
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float)) or lease_seconds <= 0:
            raise InputInvalidError(f"lease_seconds must be > 0, got: {lease_seconds!r}")
        if rec["status"] != "in_progress" or rec["dispatch_id"] != dispatch_id:
            raise ContractViolationError(
                f"Active dispatch mismatch for task {task_id!r}: expected {rec['dispatch_id']!r}, got {dispatch_id!r}"
            )
        now_dt = _resolve_now(now)
        rec["lease_expires_at"] = format_utc(now_dt + timedelta(seconds=float(lease_seconds)))
        rec["updated_at"] = format_utc(now_dt)
        self._persist()
        return copy.deepcopy(rec)

    def mark_waiting_decision(
        self,
        task_id: str,
        dispatch_id: str,
        gate_id: str,
        *,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """将执行中的任务挂起至 ``waiting_decision`` 并关联决策门禁 ID。"""
        rec = self._require_record(task_id)
        gid = _validate_non_empty_str(gate_id, "gate_id")
        if rec["status"] != "in_progress" or rec["dispatch_id"] != dispatch_id:
            raise ContractViolationError(
                f"Active dispatch mismatch for task {task_id!r}: expected {rec['dispatch_id']!r}"
            )
        now_dt = _resolve_now(now)
        rec["status"] = "waiting_decision"
        rec["pending_gate_id"] = gid
        rec["lease_expires_at"] = None
        rec["updated_at"] = format_utc(now_dt)
        self._persist()
        return copy.deepcopy(rec)

    def resume_from_decision(
        self,
        task_id: str,
        gate_id: str,
        *,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """决策门禁裁决后将任务恢复为 ``pending``，等待下一轮认领。"""
        rec = self._require_record(task_id)
        if rec["status"] != "waiting_decision" or rec.get("pending_gate_id") != gate_id:
            raise ContractViolationError(
                f"Task {task_id!r} is not waiting on gate {gate_id!r}"
            )
        now_dt = _resolve_now(now)
        rec["status"] = "pending"
        rec["pending_gate_id"] = None
        rec["worker_id"] = None
        rec["dispatch_id"] = None
        rec["updated_at"] = format_utc(now_dt)
        self._persist()
        return copy.deepcopy(rec)

    def complete(
        self,
        task_id: str,
        dispatch_id: str,
        result: dict[str, Any],
        *,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """校验 ``dispatch_id`` 后将任务标记为 ``done`` 并保存结构化回执。"""
        rec = self._require_record(task_id)
        if rec["status"] != "in_progress" or rec["dispatch_id"] != dispatch_id:
            raise ContractViolationError(
                f"Active dispatch mismatch for task {task_id!r}: expected {rec['dispatch_id']!r}"
            )
        now_dt = _resolve_now(now)
        rec["status"] = "done"
        rec["result"] = copy.deepcopy(result)
        rec["lease_expires_at"] = None
        rec["updated_at"] = format_utc(now_dt)
        self._persist()
        return copy.deepcopy(rec)

    def fail(
        self,
        task_id: str,
        dispatch_id: str,
        reason: str,
        *,
        max_retries: int = 2,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """记录任务失败：未超 ``max_retries`` 退回 ``pending`` 重试，超限自动熔断为 ``blocked``。"""
        rec = self._require_record(task_id)
        msg = _validate_non_empty_str(reason, "reason")
        if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
            raise InputInvalidError(f"max_retries must be an integer >= 0, got: {max_retries!r}")
        if rec["status"] != "in_progress" or rec["dispatch_id"] != dispatch_id:
            raise ContractViolationError(
                f"Active dispatch mismatch for task {task_id!r}: expected {rec['dispatch_id']!r}"
            )
        now_dt = _resolve_now(now)
        ts = format_utc(now_dt)
        rec["failure_count"] = int(rec.get("failure_count", 0)) + 1
        rec.setdefault("errors", []).append({"dispatch_id": dispatch_id, "reason": msg, "at": ts})
        rec["status"] = "blocked" if rec["failure_count"] > max_retries else "pending"
        rec["worker_id"] = None
        rec["dispatch_id"] = None
        rec["lease_expires_at"] = None
        rec["updated_at"] = ts
        self._persist()
        return copy.deepcopy(rec)

    def reclaim_expired(self, *, now: str | datetime | None = None) -> list[str]:
        """回收所有租约已过期的 ``in_progress`` 任务并退回 ``pending``。"""
        now_dt = _resolve_now(now)
        ts = format_utc(now_dt)
        reclaimed: list[str] = []
        for tid in sorted(self._records):
            rec = self._records[tid]
            exp = rec.get("lease_expires_at")
            if rec["status"] == "in_progress" and exp and parse_as_of(exp) <= now_dt:
                rec["status"] = "pending"
                rec["worker_id"] = None
                rec["dispatch_id"] = None
                rec["lease_expires_at"] = None
                rec["updated_at"] = ts
                reclaimed.append(tid)
        if reclaimed:
            self._persist()
        return reclaimed

    def snapshot(self) -> dict[str, Any]:
        """导出跨 Session 交接所需的紧凑进度快照。"""
        by_status: dict[str, list[str]] = {st: [] for st in sorted(TASK_STATUSES)}
        for tid in sorted(self._records):
            by_status[self._records[tid]["status"]].append(tid)
        return {
            "total_tasks": len(self._records),
            "counts": {st: len(ids) for st, ids in by_status.items()},
            "ready_tasks": self.ready_tasks(),
            "in_progress": by_status["in_progress"],
            "waiting_decision": by_status["waiting_decision"],
            "blocked": by_status["blocked"],
            "done": by_status["done"],
        }


# ---------------------------------------------------------------------------
# 2. Durable Event Log & Step Memoization
# ---------------------------------------------------------------------------


class EventLog:
    """基于 JSONL 的追加式事实日志，支持 ``request_id`` 幂等去重与状态推导。

    副作用：读写 ``log_path``。
    """

    def __init__(self, log_path: pathlib.Path | str) -> None:
        self.log_path = pathlib.Path(log_path).expanduser().resolve()

    def append(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
        task_id: str | None = None,
        dispatch_id: str | None = None,
        timestamp: str | datetime | None = None,
    ) -> dict[str, Any]:
        """追加事件；若 ``request_id`` 已存在则直接返回原事件（幂等）。"""
        etype = _validate_non_empty_str(event_type, "event_type")
        if not isinstance(payload, dict):
            raise InputInvalidError("payload must be a dict")
        req_id = request_id.strip() if isinstance(request_id, str) and request_id.strip() else None

        if req_id is not None:
            for existing in read_jsonl(self.log_path):
                if existing.get("request_id") == req_id:
                    return existing

        event = {
            "event_id": f"evt_{uuid.uuid4().hex[:12]}",
            "event_type": etype,
            "request_id": req_id,
            "task_id": task_id,
            "dispatch_id": dispatch_id,
            "timestamp": format_utc(_resolve_now(timestamp)),
            "payload": copy.deepcopy(payload),
        }
        append_jsonl(self.log_path, event)
        return event

    def replay(
        self,
        *,
        task_id: str | None = None,
        event_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """按写入顺序回放事实日志，支持按 ``task_id`` 与 ``event_type`` 过滤。"""
        events = read_jsonl(self.log_path)
        out: list[dict[str, Any]] = []
        for ev in events:
            if task_id is not None and ev.get("task_id") != task_id:
                continue
            if event_type is not None and ev.get("event_type") != event_type:
                continue
            out.append(ev)
        return out

    def derive_task_states(self) -> dict[str, dict[str, Any]]:
        """从不可变事实日志确定性推导出各任务最新运行态（Durable Facts -> Derived State）。"""
        states: dict[str, dict[str, Any]] = {}
        for ev in read_jsonl(self.log_path):
            tid = ev.get("task_id")
            if not tid:
                continue
            entry = states.setdefault(
                str(tid),
                {
                    "task_id": str(tid),
                    "status": "pending",
                    "dispatch_id": None,
                    "event_count": 0,
                    "last_event_type": None,
                    "last_timestamp": None,
                    "last_payload": {},
                },
            )
            etype = str(ev.get("event_type", ""))
            payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
            if etype in _EVENT_STATUS_MAP:
                entry["status"] = _EVENT_STATUS_MAP[etype]
            elif isinstance(payload.get("status"), str) and payload["status"] in TASK_STATUSES:
                entry["status"] = payload["status"]
            if ev.get("dispatch_id") is not None:
                entry["dispatch_id"] = ev["dispatch_id"]
            entry["event_count"] += 1
            entry["last_event_type"] = etype
            entry["last_timestamp"] = ev.get("timestamp")
            entry["last_payload"] = copy.deepcopy(payload)
        return states


def step_key(task_id: str, step_name: str, payload: Any) -> str:
    """为昂贵或有外部副作用的步骤生成确定性幂等键。"""
    tid = _validate_non_empty_str(task_id, "task_id")
    sname = _validate_non_empty_str(step_name, "step_name")
    return cache_key(f"step:{tid}:{sname}", payload)


class StepMemo:
    """步级结果幂等缓存，崩溃重跑前先查命中以避免重复计费或重复写入。

    副作用：原子读写 ``store_path`` JSON 文件。
    """

    def __init__(self, store_path: pathlib.Path | str) -> None:
        self.store_path = pathlib.Path(store_path).expanduser().resolve()
        self._entries: dict[str, dict[str, Any]] = {}
        if self.store_path.is_file():
            raw = read_json(self.store_path)
            for k, v in (raw.get("entries") or {}).items():
                if isinstance(v, dict):
                    self._entries[str(k)] = copy.deepcopy(v)

    def get(self, key: str) -> dict[str, Any] | None:
        """读取已缓存步骤记录；未命中返回 ``None``。"""
        entry = self._entries.get(key)
        return copy.deepcopy(entry) if entry is not None else None

    def record(
        self,
        key: str,
        result: Any,
        *,
        metadata: dict[str, Any] | None = None,
        timestamp: str | datetime | None = None,
    ) -> dict[str, Any]:
        """原子记录步骤结果并返回条目副本。"""
        cleaned_key = _validate_non_empty_str(key, "key")
        entry = {
            "key": cleaned_key,
            "result": copy.deepcopy(result),
            "metadata": copy.deepcopy(metadata) if metadata else {},
            "recorded_at": format_utc(_resolve_now(timestamp)),
        }
        self._entries[cleaned_key] = entry
        write_json(self.store_path, {"entries": self._entries})
        return copy.deepcopy(entry)


# ---------------------------------------------------------------------------
# 3. Clean Handoff Envelopes & Decision Gate Store
# ---------------------------------------------------------------------------


def build_dispatch_envelope(
    task_id: str,
    dispatch_id: str,
    *,
    goal: str,
    acceptance_criteria: Sequence[str],
    workspace_path: str | pathlib.Path | None = None,
    mode: Literal["read_only", "read_write"] = "read_write",
    budget_usd: float | None = None,
    context_refs: Sequence[str] = (),
) -> dict[str, Any]:
    """构造多 Agent 派单信封，仅传递任务目标、验收标准、工作区与硬边界。

    副作用：无（纯计算）。
    """
    tid = _validate_non_empty_str(task_id, "task_id")
    did = _validate_non_empty_str(dispatch_id, "dispatch_id")
    clean_goal = _validate_non_empty_str(goal, "goal")
    criteria = [_validate_non_empty_str(c, "acceptance_criteria") for c in acceptance_criteria]
    if not criteria:
        raise InputInvalidError("acceptance_criteria must contain at least one criterion")
    if mode not in DISPATCH_MODES:
        raise InputInvalidError(f"mode must be one of {sorted(DISPATCH_MODES)}, got: {mode!r}")
    if budget_usd is not None:
        if isinstance(budget_usd, bool) or not isinstance(budget_usd, (int, float)) or budget_usd < 0:
            raise InputInvalidError(f"budget_usd must be >= 0, got: {budget_usd!r}")
    return {
        "task_id": tid,
        "dispatch_id": did,
        "goal": clean_goal,
        "acceptance_criteria": criteria,
        "workspace_path": str(workspace_path) if workspace_path is not None else None,
        "mode": mode,
        "budget_usd": float(budget_usd) if budget_usd is not None else None,
        "context_refs": [str(ref) for ref in context_refs],
    }


def build_worker_result(
    task_id: str,
    dispatch_id: str,
    *,
    status: Literal["done", "failed", "blocked", "waiting_decision"],
    summary: str,
    artifacts: Sequence[str] = (),
    checks: Sequence[dict[str, Any]] = (),
    open_gaps: Sequence[str] = (),
) -> dict[str, Any]:
    """构造结构化 Worker 回执，只携带客观产物、检查结果和验证缺口。

    副作用：无（纯计算）。
    """
    tid = _validate_non_empty_str(task_id, "task_id")
    did = _validate_non_empty_str(dispatch_id, "dispatch_id")
    if status not in WORKER_RESULT_STATUSES:
        raise InputInvalidError(
            f"status must be one of {sorted(WORKER_RESULT_STATUSES)}, got: {status!r}"
        )
    clean_summary = _validate_non_empty_str(summary, "summary")
    return {
        "task_id": tid,
        "dispatch_id": did,
        "status": status,
        "summary": clean_summary,
        "artifacts": [str(a) for a in artifacts],
        "checks": [copy.deepcopy(c) for c in checks],
        "open_gaps": [str(g) for g in open_gaps],
    }


class DecisionStore:
    """决策门禁存储（对应 ask / reply），在明确裁决前保持未决状态。

    副作用：仅在传入 ``store_path`` 时原子读写该 JSON 文件。
    """

    def __init__(self, store_path: pathlib.Path | str | None = None) -> None:
        self.store_path = (
            pathlib.Path(store_path).expanduser().resolve() if store_path is not None else None
        )
        self._gates: dict[str, dict[str, Any]] = {}
        if self.store_path is not None and self.store_path.is_file():
            raw = read_json(self.store_path)
            for item in raw.get("gates") or []:
                if isinstance(item, dict) and item.get("gate_id"):
                    self._gates[str(item["gate_id"])] = copy.deepcopy(item)

    def _persist(self) -> None:
        if self.store_path is None:
            return
        write_json(
            self.store_path,
            {"gates": [self._gates[gid] for gid in sorted(self._gates)]},
        )

    def open_gate(
        self,
        task_id: str,
        dispatch_id: str,
        *,
        question: str,
        options: Sequence[str] = (),
        recommended: str | None = None,
        impact: str | None = None,
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """创建一条待裁决的决策门禁。"""
        tid = _validate_non_empty_str(task_id, "task_id")
        did = _validate_non_empty_str(dispatch_id, "dispatch_id")
        q = _validate_non_empty_str(question, "question")
        ts = format_utc(_resolve_now(now))
        gid = f"gate_{uuid.uuid4().hex[:12]}"
        gate = {
            "gate_id": gid,
            "task_id": tid,
            "dispatch_id": did,
            "status": "pending",
            "question": q,
            "options": [str(o) for o in options],
            "recommended": recommended,
            "impact": impact,
            "decision": None,
            "resolved_by": None,
            "rationale": None,
            "opened_at": ts,
            "resolved_at": None,
        }
        self._gates[gid] = gate
        self._persist()
        return copy.deepcopy(gate)

    def resolve_gate(
        self,
        gate_id: str,
        *,
        decision: str,
        resolved_by: str,
        rationale: str = "",
        now: str | datetime | None = None,
    ) -> dict[str, Any]:
        """对未决门禁写入裁决；已裁决门禁重复写入抛 ``ContractViolationError``。"""
        if gate_id not in self._gates:
            raise InputInvalidError(f"Unknown gate_id: {gate_id!r}")
        gate = self._gates[gate_id]
        if gate["status"] != "pending":
            raise ContractViolationError(f"Gate {gate_id!r} is already resolved")
        gate["status"] = "resolved"
        gate["decision"] = _validate_non_empty_str(decision, "decision")
        gate["resolved_by"] = _validate_non_empty_str(resolved_by, "resolved_by")
        gate["rationale"] = rationale
        gate["resolved_at"] = format_utc(_resolve_now(now))
        self._persist()
        return copy.deepcopy(gate)

    def get_gate(self, gate_id: str) -> dict[str, Any] | None:
        gate = self._gates.get(gate_id)
        return copy.deepcopy(gate) if gate is not None else None

    def list_pending(self, *, task_id: str | None = None) -> list[dict[str, Any]]:
        """列出所有尚未裁决的门禁记录。"""
        out: list[dict[str, Any]] = []
        for gid in sorted(self._gates):
            gate = self._gates[gid]
            if gate["status"] != "pending":
                continue
            if task_id is not None and gate["task_id"] != task_id:
                continue
            out.append(copy.deepcopy(gate))
        return out


# ---------------------------------------------------------------------------
# 4. Isolated Git Worktree Lifecycle
# ---------------------------------------------------------------------------


def _run_git(
    cwd: pathlib.Path,
    args: Sequence[str],
    *,
    timeout_seconds: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SourceUnavailableError("git executable not found in PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise SourceUnavailableError(f"git {' '.join(args)} timed out after {timeout_seconds}s") from exc
    return proc


def create_task_worktree(
    repo_root: pathlib.Path | str,
    task_id: str,
    *,
    base_ref: str = "HEAD",
    worktree_root: pathlib.Path | str | None = None,
    branch_prefix: str = "agent/",
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """为单个 Agent 任务创建独立分支与物理隔离的 ``git worktree``。

    输入：Git 仓库根目录 ``repo_root``、安全 ``task_id``、基准引用 ``base_ref`` 及可选
    ``worktree_root``（默认位于 ``<repo_root>/.worktrees``）。
    输出：``{task_id, branch, path, base_ref}``。
    副作用：调用 ``git worktree add`` 创建新分支与目录。
    失败：参数非法抛 ``InputInvalidError``；路径冲突或 git 失败抛 ``ContractViolationError`` / ``SourceUnavailableError``。
    """
    tid = _validate_safe_task_id(task_id)
    repo = pathlib.Path(repo_root).expanduser().resolve()
    if not repo.is_dir():
        raise InputInvalidError(f"repo_root does not exist: {repo}")
    wt_root = (
        pathlib.Path(worktree_root).expanduser().resolve()
        if worktree_root is not None
        else (repo / ".worktrees").resolve()
    )
    wt_path = (wt_root / tid).resolve()
    if wt_path.parent != wt_root:
        raise InputInvalidError(f"Invalid worktree path resolved outside worktree_root: {wt_path}")
    if wt_path.exists():
        raise ContractViolationError(f"Worktree path already exists: {wt_path}")

    wt_root.mkdir(parents=True, exist_ok=True)
    branch = f"{branch_prefix}{tid}"
    proc = _run_git(
        repo,
        ["worktree", "add", "-b", branch, str(wt_path), base_ref],
        timeout_seconds=timeout_seconds,
    )
    if proc.returncode != 0:
        raise ContractViolationError(
            f"git worktree add failed (code={proc.returncode}): {proc.stderr.strip()}"
        )
    return {
        "task_id": tid,
        "branch": branch,
        "path": str(wt_path),
        "base_ref": base_ref,
    }


def inspect_worktree_state(
    worktree_path: pathlib.Path | str,
    *,
    base_ref: str | None = None,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """只读检查 worktree 是否干净、当前 HEAD 及相对 ``base_ref`` 的改动文件列表。

    副作用：只读调用 ``git``。
    """
    wt = pathlib.Path(worktree_path).expanduser().resolve()
    if not wt.is_dir():
        raise InputInvalidError(f"worktree_path does not exist: {wt}")

    status_proc = _run_git(wt, ["status", "--porcelain=v1"], timeout_seconds=timeout_seconds)
    if status_proc.returncode != 0:
        raise ContractViolationError(
            f"git status failed in {wt}: {status_proc.stderr.strip()}"
        )
    staged: list[str] = []
    unstaged: list[str] = []
    untracked: list[str] = []
    for line in status_proc.stdout.splitlines():
        if len(line) < 4:
            continue
        x, y, rel = line[0], line[1], line[3:]
        if x == "?" and y == "?":
            untracked.append(rel)
        else:
            if x != " ":
                staged.append(rel)
            if y != " ":
                unstaged.append(rel)

    head_proc = _run_git(wt, ["rev-parse", "HEAD"], timeout_seconds=timeout_seconds)
    head_commit = head_proc.stdout.strip() if head_proc.returncode == 0 else None

    changed_vs_base: list[dict[str, str]] = []
    if base_ref:
        diff_proc = _run_git(
            wt,
            ["diff", "--name-status", f"{base_ref}...HEAD"],
            timeout_seconds=timeout_seconds,
        )
        if diff_proc.returncode != 0:
            raise ContractViolationError(
                f"git diff against {base_ref!r} failed: {diff_proc.stderr.strip()}"
            )
        for line in diff_proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                changed_vs_base.append({"status": parts[0], "path": parts[-1]})

    return {
        "path": str(wt),
        "head_commit": head_commit,
        "is_clean": not (staged or unstaged or untracked),
        "staged": staged,
        "unstaged": unstaged,
        "untracked": untracked,
        "changed_vs_base": changed_vs_base,
    }


def remove_task_worktree(
    repo_root: pathlib.Path | str,
    worktree_path: pathlib.Path | str,
    *,
    delete_branch: bool = False,
    force: bool = False,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """安全移除任务 worktree 与可选分支；默认在存在未提交改动时拒绝删除。

    副作用：调用 ``git worktree remove``（及可选 ``git branch -d/-D``）。
    """
    repo = pathlib.Path(repo_root).expanduser().resolve()
    wt = pathlib.Path(worktree_path).expanduser().resolve()
    if not repo.is_dir():
        raise InputInvalidError(f"repo_root does not exist: {repo}")
    if not wt.is_dir():
        raise InputInvalidError(f"worktree_path does not exist: {wt}")

    if not force:
        state = inspect_worktree_state(wt, timeout_seconds=timeout_seconds)
        if not state["is_clean"]:
            raise ContractViolationError(
                f"Refusing to remove dirty worktree {wt}; commit/stash changes or pass force=True"
            )

    branch_name: str | None = None
    if delete_branch:
        br_proc = _run_git(wt, ["rev-parse", "--abbrev-ref", "HEAD"], timeout_seconds=timeout_seconds)
        if br_proc.returncode == 0:
            candidate = br_proc.stdout.strip()
            if candidate and candidate != "HEAD":
                branch_name = candidate

    rm_args = ["worktree", "remove"]
    if force:
        rm_args.append("--force")
    rm_args.append(str(wt))
    rm_proc = _run_git(repo, rm_args, timeout_seconds=timeout_seconds)
    if rm_proc.returncode != 0:
        raise ContractViolationError(
            f"git worktree remove failed (code={rm_proc.returncode}): {rm_proc.stderr.strip()}"
        )

    branch_deleted = False
    if delete_branch and branch_name:
        flag = "-D" if force else "-d"
        del_proc = _run_git(repo, ["branch", flag, branch_name], timeout_seconds=timeout_seconds)
        if del_proc.returncode != 0:
            raise ContractViolationError(
                f"git branch {flag} {branch_name!r} failed: {del_proc.stderr.strip()}"
            )
        branch_deleted = True

    return {
        "removed_path": str(wt),
        "branch": branch_name,
        "branch_deleted": branch_deleted,
    }


def detect_branch_overlaps(
    repo_root: pathlib.Path | str,
    branches: Sequence[str],
    *,
    base_ref: str = "HEAD",
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """只读检查多个并行任务分支相对 ``base_ref`` 的改动文件，识别多分支重叠文件。

    输入：Git 仓库根目录 ``repo_root``、分支/引用列表 ``branches`` 与基准引用 ``base_ref``。
    输出：``{base_ref, branch_files, overlaps, has_overlaps}``。
    副作用：只读调用 ``git diff --name-only``。
    """
    repo = pathlib.Path(repo_root).expanduser().resolve()
    if not repo.is_dir():
        raise InputInvalidError(f"repo_root does not exist: {repo}")
    cleaned_branches = [_validate_non_empty_str(b, "branches") for b in branches]

    branch_files: dict[str, list[str]] = {}
    file_to_branches: dict[str, list[str]] = {}
    for br in cleaned_branches:
        proc = _run_git(
            repo,
            ["diff", "--name-only", f"{base_ref}...{br}"],
            timeout_seconds=timeout_seconds,
        )
        if proc.returncode != 0:
            raise ContractViolationError(
                f"git diff --name-only {base_ref}...{br} failed: {proc.stderr.strip()}"
            )
        files = sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()})
        branch_files[br] = files
        for fpath in files:
            file_to_branches.setdefault(fpath, []).append(br)

    overlaps = {
        fpath: sorted(dict.fromkeys(brs))
        for fpath, brs in sorted(file_to_branches.items())
        if len(set(brs)) >= 2
    }
    return {
        "base_ref": base_ref,
        "branch_files": branch_files,
        "overlaps": overlaps,
        "has_overlaps": bool(overlaps),
    }


def check_merge_cleanliness(
    repo_root: pathlib.Path | str,
    source_ref: str,
    target_ref: str = "HEAD",
    *,
    timeout_seconds: float = 30.0,
) -> dict[str, Any]:
    """使用 ``git merge-tree --write-tree`` 只读预检合并是否干净及冲突文件列表。

    不修改工作区、暂存区或任何分支引用（要求 Git >= 2.38）。
    输出：``{source_ref, target_ref, can_merge_cleanly, tree_oid, conflict_files}``。
    副作用：只读调用 ``git merge-tree``。
    """
    repo = pathlib.Path(repo_root).expanduser().resolve()
    if not repo.is_dir():
        raise InputInvalidError(f"repo_root does not exist: {repo}")
    src = _validate_non_empty_str(source_ref, "source_ref")
    tgt = _validate_non_empty_str(target_ref, "target_ref")

    proc = _run_git(
        repo,
        ["merge-tree", "--write-tree", "--name-only", tgt, src],
        timeout_seconds=timeout_seconds,
    )
    if proc.returncode not in (0, 1):
        raise ContractViolationError(
            f"git merge-tree failed (code={proc.returncode}): {proc.stderr.strip()}"
        )

    lines = proc.stdout.splitlines()
    tree_oid = lines[0].strip() if lines else None
    conflict_files: list[str] = []
    if proc.returncode == 1:
        for line in lines[1:]:
            if not line.strip():
                break
            conflict_files.append(line.strip())

    return {
        "source_ref": src,
        "target_ref": tgt,
        "can_merge_cleanly": proc.returncode == 0,
        "tree_oid": tree_oid,
        "conflict_files": sorted(dict.fromkeys(conflict_files)),
    }


# ---------------------------------------------------------------------------
# 5. File Ownership Scope Isolation & Long-Running Stall Detection
# ---------------------------------------------------------------------------


def _normalize_scope_path(raw: str) -> str:
    cleaned = _validate_non_empty_str(raw, "path").replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = re.sub(r"/{2,}", "/", cleaned)
    if cleaned != "/":
        cleaned = cleaned.rstrip("/")
    return cleaned


def _has_glob(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "["))


def _scope_static_prefix(pattern: str) -> str:
    parts = pattern.split("/")
    static: list[str] = []
    for part in parts:
        if _has_glob(part):
            break
        static.append(part)
    return "/".join(static)


def _path_matches_scope(path: str, pattern: str) -> bool:
    norm_path = _normalize_scope_path(path)
    norm_pat = _normalize_scope_path(pattern)
    if norm_path == norm_pat:
        return True
    if not _has_glob(norm_pat):
        return norm_path.startswith(norm_pat + "/")
    if norm_pat.endswith("/**"):
        prefix = norm_pat[:-3].rstrip("/")
        if not prefix or norm_path == prefix or norm_path.startswith(prefix + "/"):
            return True
    return fnmatch.fnmatch(norm_path, norm_pat)


def _scopes_overlap(pat_a: str, pat_b: str) -> bool:
    a = _normalize_scope_path(pat_a)
    b = _normalize_scope_path(pat_b)
    if _path_matches_scope(a, b) or _path_matches_scope(b, a):
        return True
    if _has_glob(a) or _has_glob(b):
        pa = _scope_static_prefix(a)
        pb = _scope_static_prefix(b)
        if not pa or not pb:
            return True
        if pa == pb or pa.startswith(pb + "/") or pb.startswith(pa + "/"):
            if not _has_glob(a):
                return _path_matches_scope(a, b)
            if not _has_glob(b):
                return _path_matches_scope(b, a)
            return True
    return False


def validate_scope_isolation(task_scopes: dict[str, Sequence[str]]) -> dict[str, Any]:
    """派单前检查多个并行任务声明的 ``owned_paths`` 是否存在重叠。

    输入：``{task_id: [相对路径/目录/glob 模式, ...]}``。
    输出：``{is_isolated, conflicts}``，每条冲突含 ``tasks`` 与 ``patterns``。
    副作用：无（纯计算）。
    """
    if not isinstance(task_scopes, dict):
        raise InputInvalidError("task_scopes must be a dict mapping task_id to path patterns")
    normalized: dict[str, list[str]] = {}
    for tid, pats in task_scopes.items():
        clean_tid = _validate_non_empty_str(tid, "task_id")
        if isinstance(pats, (str, bytes)) or not isinstance(pats, Sequence):
            raise InputInvalidError(f"Scope patterns for {clean_tid!r} must be a sequence of strings")
        normalized[clean_tid] = [_normalize_scope_path(p) for p in pats]

    conflicts: list[dict[str, Any]] = []
    tids = sorted(normalized)
    for idx, t1 in enumerate(tids):
        for t2 in tids[idx + 1 :]:
            for p1 in normalized[t1]:
                for p2 in normalized[t2]:
                    if _scopes_overlap(p1, p2):
                        conflicts.append({"tasks": [t1, t2], "patterns": [p1, p2]})
    return {
        "is_isolated": not conflicts,
        "conflicts": conflicts,
    }


def verify_worktree_scope(
    changed_paths: Sequence[str],
    owned_paths: Sequence[str],
) -> dict[str, Any]:
    """校验 Worker 实际改动文件是否全部落在其声明的 ``owned_paths`` 范围内。

    输入：实际改动相对路径列表与允许的路径/目录/glob 模式列表。
    输出：``{within_scope, in_scope, out_of_scope}``。
    副作用：无（纯计算）。
    """
    if isinstance(owned_paths, (str, bytes)) or not isinstance(owned_paths, Sequence) or not owned_paths:
        raise InputInvalidError("owned_paths must be a non-empty sequence of scope patterns")
    norm_owned = [_normalize_scope_path(p) for p in owned_paths]
    in_scope: list[str] = []
    out_of_scope: list[str] = []
    for raw_path in changed_paths:
        norm_p = _normalize_scope_path(raw_path)
        if any(_path_matches_scope(norm_p, pat) for pat in norm_owned):
            in_scope.append(norm_p)
        else:
            out_of_scope.append(norm_p)
    return {
        "within_scope": not out_of_scope,
        "in_scope": sorted(dict.fromkeys(in_scope)),
        "out_of_scope": sorted(dict.fromkeys(out_of_scope)),
    }


def detect_orchestration_stall(
    ledger_snapshot: dict[str, Any],
    events: Sequence[dict[str, Any]],
    *,
    now: str | datetime | None = None,
    idle_seconds: float = 900.0,
    repeat_threshold: int = 3,
) -> dict[str, Any]:
    """结合 ``TaskLedger.snapshot()`` 与 ``EventLog.replay()`` 检测编排停滞与重复失败循环。

    识别三类异常信号：
      1. ``global_deadlock``：仍有未完成任务，但既无 ``in_progress`` 也无 ``ready_tasks``；
      2. ``task_idle``：某 ``in_progress`` 任务超过 ``idle_seconds`` 无新事件；
      3. ``repeated_failure_loop``：某任务尾部连续出现 ``repeat_threshold`` 次相同错误指纹。

    副作用：无（纯计算；未提供 ``now`` 时读取当前 UTC 时钟）。
    """
    if isinstance(idle_seconds, bool) or not isinstance(idle_seconds, (int, float)) or idle_seconds < 0:
        raise InputInvalidError(f"idle_seconds must be >= 0, got: {idle_seconds!r}")
    if isinstance(repeat_threshold, bool) or not isinstance(repeat_threshold, int) or repeat_threshold < 2:
        raise InputInvalidError(f"repeat_threshold must be an integer >= 2, got: {repeat_threshold!r}")

    now_dt = _resolve_now(now)
    signals: list[dict[str, Any]] = []

    total = int(ledger_snapshot.get("total_tasks", 0))
    done_ids = list(ledger_snapshot.get("done") or ())
    in_progress_ids = list(ledger_snapshot.get("in_progress") or ())
    ready_ids = list(ledger_snapshot.get("ready_tasks") or ())
    waiting_ids = list(ledger_snapshot.get("waiting_decision") or ())
    blocked_ids = list(ledger_snapshot.get("blocked") or ())

    if total > 0 and len(done_ids) < total and not in_progress_ids and not ready_ids:
        signals.append(
            {
                "kind": "global_deadlock",
                "waiting_decision": waiting_ids,
                "blocked": blocked_ids,
            }
        )

    last_event_by_task: dict[str, tuple[datetime, str]] = {}
    failure_sigs_by_task: dict[str, list[str]] = {}
    for ev in events:
        tid = ev.get("task_id")
        if not tid:
            continue
        tid_str = str(tid)
        ts_raw = ev.get("timestamp")
        if ts_raw:
            ts_dt = parse_as_of(str(ts_raw))
            prev = last_event_by_task.get(tid_str)
            if prev is None or ts_dt >= prev[0]:
                last_event_by_task[tid_str] = (ts_dt, str(ts_raw))

        etype = str(ev.get("event_type", ""))
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        err_text = payload.get("error") or payload.get("reason")
        if etype in ("task_failed", "step_failed", "tool_error") or err_text:
            sig = re.sub(r"\s+", " ", str(err_text or etype)).strip().lower()
            failure_sigs_by_task.setdefault(tid_str, []).append(sig)
        elif etype in ("task_completed", "step_succeeded"):
            failure_sigs_by_task[tid_str] = []

    for tid in sorted(in_progress_ids):
        last = last_event_by_task.get(tid)
        if last is None:
            continue
        elapsed = (now_dt - last[0]).total_seconds()
        if elapsed >= float(idle_seconds):
            signals.append(
                {
                    "kind": "task_idle",
                    "task_id": tid,
                    "idle_seconds": round(elapsed, 1),
                    "last_event_at": last[1],
                }
            )

    for tid, sigs in sorted(failure_sigs_by_task.items()):
        if len(sigs) < repeat_threshold:
            continue
        tail_sig = sigs[-1]
        streak = 0
        for s in reversed(sigs):
            if s == tail_sig:
                streak += 1
            else:
                break
        if streak >= repeat_threshold:
            signals.append(
                {
                    "kind": "repeated_failure_loop",
                    "task_id": tid,
                    "repeat_count": streak,
                    "signature": tail_sig,
                }
            )

    return {
        "stalled": bool(signals),
        "signals": signals,
    }


# ---------------------------------------------------------------------------
# 6. Incremental Workspace SHA-256 Manifest & Diff (Symlink-Safe, Bounded)
# ---------------------------------------------------------------------------

DEFAULT_MANIFEST_MAX_FILES = 50_000
DEFAULT_MANIFEST_MAX_BYTES = 2 * 1024 * 1024 * 1024


class ManifestCache:
    """进程内线程安全文件摘要缓存，按 ``(dev, ino, size, mtime_ns, ctime_ns)`` 复用未变文件 SHA-256。"""

    def __init__(self, limit: int = DEFAULT_MANIFEST_MAX_FILES) -> None:
        if type(limit) is not int or limit < 1:
            raise InputInvalidError("limit must be a positive integer")
        self._entries: dict[str, tuple[tuple[int, ...], str]] = {}
        self._limit = limit
        self._lock = Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)

    def lookup(self, path: str, metadata: tuple[int, ...]) -> str | None:
        with self._lock:
            entry = self._entries.get(path)
        return entry[1] if entry is not None and entry[0] == metadata else None

    def remember(self, path: str, metadata: tuple[int, ...], digest: str) -> None:
        with self._lock:
            self._entries[path] = (metadata, digest)
            if len(self._entries) > self._limit:
                for stale in list(self._entries)[: max(1, self._limit // 2)]:
                    del self._entries[stale]

    def retain(self, seen: set[str]) -> None:
        with self._lock:
            for path in [known for known in self._entries if known not in seen]:
                del self._entries[path]


class _NotRegularFile(Exception):
    pass


def _stat_metadata(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _os_error_reason(error: OSError) -> str:
    if isinstance(error, FileNotFoundError):
        return "disappeared_during_scan"
    if isinstance(error, PermissionError):
        return "permission_denied"
    if error.errno == errno.ELOOP:
        return "symlink"
    return type(error).__name__


def _hash_regular_file_nofollow(path: pathlib.Path) -> tuple[str | None, str | None]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        return None, _os_error_reason(exc)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            return None, None
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb", closefd=False) as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        after = os.fstat(fd)
    except OSError as exc:
        return None, _os_error_reason(exc)
    finally:
        os.close(fd)

    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ):
        return None, "changed_during_scan"
    try:
        current = path.lstat()
    except OSError as exc:
        return None, _os_error_reason(exc)
    if (before.st_dev, before.st_ino) != (current.st_dev, current.st_ino):
        return None, "changed_during_scan"
    return digest.hexdigest(), None


def snapshot_workspace_manifest(
    root: pathlib.Path | str,
    *,
    cache: ManifestCache | None = None,
    max_files: int = DEFAULT_MANIFEST_MAX_FILES,
    max_hash_bytes: int = DEFAULT_MANIFEST_MAX_BYTES,
) -> dict[str, Any]:
    """对目录生成有界、防软链逃逸的相对路径 SHA-256 文件清单；不完整扫描显式标出 ``complete=False``。

    副作用：只读遍历目录与文件内容；若传入 ``cache`` 会更新其内存条目。
    失败：``root`` 非目录或上限参数非法时抛 ``InputInvalidError``。
    """
    if type(max_files) is not int or max_files < 1:
        raise InputInvalidError("max_files must be a positive integer")
    if type(max_hash_bytes) is not int or max_hash_bytes < 1:
        raise InputInvalidError("max_hash_bytes must be a positive integer")
    root_path = pathlib.Path(root).expanduser()
    if not root_path.is_dir():
        raise InputInvalidError(f"root must be an existing directory: {root_path}")

    issues: list[dict[str, str]] = []
    skipped_symlinks = 0
    total_bytes = 0
    candidates: list[tuple[str, pathlib.Path, os.stat_result]] = []

    def _walk_error(error: OSError) -> None:
        rel = str(pathlib.Path(error.filename).relative_to(root_path)) if error.filename else "."
        issues.append({"path": rel, "reason": type(error).__name__})

    for directory, dirnames, filenames in os.walk(
        root_path, topdown=True, followlinks=False, onerror=_walk_error
    ):
        dirnames.sort()
        filenames.sort()
        for name in list(dirnames):
            p = pathlib.Path(directory) / name
            try:
                if p.is_symlink():
                    dirnames.remove(name)
                    skipped_symlinks += 1
            except OSError as exc:
                dirnames.remove(name)
                issues.append({"path": p.relative_to(root_path).as_posix(), "reason": type(exc).__name__})

        over_limit = False
        for name in filenames:
            p = pathlib.Path(directory) / name
            rel = p.relative_to(root_path).as_posix()
            if len(candidates) >= max_files or total_bytes >= max_hash_bytes:
                issues.append({"path": rel, "reason": "scan_limit"})
                over_limit = True
                break
            try:
                info = p.lstat()
            except OSError as exc:
                issues.append({"path": rel, "reason": _os_error_reason(exc)})
                continue
            if stat.S_ISLNK(info.st_mode):
                skipped_symlinks += 1
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if total_bytes + info.st_size > max_hash_bytes:
                issues.append({"path": rel, "reason": "scan_limit"})
                over_limit = True
                break
            candidates.append((rel, p, info))
            total_bytes += info.st_size
        if over_limit:
            break

    digests: dict[str, str] = {}
    reused: set[str] = set()
    for rel, p, info in candidates:
        remembered = cache.lookup(rel, _stat_metadata(info)) if cache is not None else None
        if remembered is not None:
            digests[rel] = remembered
            reused.add(rel)
        else:
            digest, problem = _hash_regular_file_nofollow(p)
            if digest is not None:
                digests[rel] = digest
            elif problem == "symlink":
                skipped_symlinks += 1
            elif problem is not None:
                issues.append({"path": rel, "reason": problem})

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rel, p, info in candidates:
        digest = digests.get(rel)
        if digest is None:
            continue
        meta = _stat_metadata(info)
        if rel in reused:
            try:
                if _stat_metadata(p.lstat()) != meta:
                    issues.append({"path": rel, "reason": "changed_during_scan"})
                    continue
            except OSError as exc:
                issues.append({"path": rel, "reason": _os_error_reason(exc)})
                continue
        entries.append({"path": rel, "size": info.st_size, "sha256": digest})
        seen.add(rel)
        if cache is not None:
            cache.remember(rel, meta, digest)

    complete = not issues
    if cache is not None and complete:
        cache.retain(seen)
    return {
        "files": entries,
        "complete": complete,
        "issues": issues,
        "skipped_symlinks": skipped_symlinks,
    }


def diff_workspace_manifests(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """比较前后两次工作区清单；仅当对侧扫描完整时才断言新增或删除，两侧均出现的文件始终比较哈希变更。"""
    if not isinstance(before, dict) or not isinstance(after, dict):
        raise InputInvalidError("before and after must be manifest dicts")
    old = {item["path"]: item for item in before.get("files", [])}
    new = {item["path"]: item for item in after.get("files", [])}
    before_complete = bool(before.get("complete"))
    after_complete = bool(after.get("complete"))

    added = [new[p] for p in sorted(new.keys() - old.keys())] if before_complete else []
    deleted = [old[p] for p in sorted(old.keys() - new.keys())] if after_complete else []
    modified = [
        {"path": p, "before": old[p], "after": new[p]}
        for p in sorted(old.keys() & new.keys())
        if old[p]["sha256"] != new[p]["sha256"]
    ]
    return {
        "complete": before_complete and after_complete,
        "added": added,
        "modified": modified,
        "deleted": deleted,
        "counts": {"added": len(added), "modified": len(modified), "deleted": len(deleted)},
    }


# ---------------------------------------------------------------------------
# 7. Per-Run Repeat Tool Call Loop Guard
# ---------------------------------------------------------------------------


class RepeatCallGuard:
    """单 Run 重复工具调用防循环守卫：连续相同调用第 ``limit`` 次拒绝，成功写操作自动重置计数。"""

    def __init__(
        self,
        *,
        limit: int = 3,
        stop_after: int = 2,
        identity_fields: dict[str, tuple[str, ...]] | None = None,
        summary_chars: int = 600,
    ) -> None:
        if type(limit) is not int or (limit != 0 and limit < 2):
            raise InputInvalidError("limit must be 0 (disabled) or an integer >= 2")
        if type(stop_after) is not int or stop_after < 1:
            raise InputInvalidError("stop_after must be a positive integer")
        self.limit = limit
        self.stop_after = stop_after
        self.identity_fields = dict(identity_fields or {"read_file": ("path", "offset", "limit")})
        self.summary_chars = summary_chars
        self._attempts: dict[str, dict[str, dict[str, Any]]] = {}

    def release(self, run_id: str) -> None:
        self._attempts.pop(str(run_id), None)

    def signature(self, tool_name: str, arguments: dict[str, Any] | None) -> str:
        args = arguments if isinstance(arguments, dict) else {}
        keys = self.identity_fields.get(tool_name)
        normalized = {k: args.get(k) for k in keys} if keys is not None else dict(args)
        encoded = json.dumps(
            normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
        )
        return f"{tool_name}\0{encoded}"

    def check(
        self,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sig = self.signature(tool_name, arguments)
        sig_hash = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]
        if self.limit == 0:
            return {"execute": True, "stop": False, "count": 0, "refusals": 0, "signature": sig_hash, "reason": ""}
        rid = str(run_id)
        entry = self._attempts.setdefault(rid, {}).setdefault(
            sig, {"count": 0, "refused": 0, "summary": None}
        )
        entry["count"] += 1
        if entry["count"] < self.limit:
            return {
                "execute": True,
                "stop": False,
                "count": entry["count"],
                "refusals": entry["refused"],
                "signature": sig_hash,
                "reason": "",
            }
        entry["refused"] += 1
        lines = [
            f"Repeated tool call: {tool_name} with identical arguments requested "
            f"{entry['count']} times without a workspace mutation in between."
        ]
        if entry["summary"]:
            lines.append(f"Last result:\n{entry['summary']}")
        return {
            "execute": False,
            "stop": entry["refused"] >= self.stop_after,
            "count": entry["count"],
            "refusals": entry["refused"],
            "signature": sig_hash,
            "reason": "\n".join(lines),
        }

    def record_outcome(
        self,
        run_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        mutates_workspace: bool = False,
        is_error: bool = False,
        outcome_unknown: bool = False,
        summary: str | None = None,
    ) -> None:
        if self.limit == 0:
            return
        rid = str(run_id)
        if mutates_workspace and not is_error and not outcome_unknown:
            self._attempts.pop(rid, None)
            return
        sig = self.signature(tool_name, arguments)
        entry = self._attempts.get(rid, {}).get(sig)
        if entry is not None and entry["summary"] is None and summary:
            text = str(summary)
            entry["summary"] = (
                text if len(text) <= self.summary_chars else text[: self.summary_chars] + "\n[…truncated]"
            )


class ToolBudget:
    """单 Run 同步预留式工具调用配额与单调截止时间账本，纯内存无外部 I/O。

    语义：
    - 每次工具执行前必须同步调用 ``admit(call_id)`` 预留额度；执行失败或策略否决不退还额度；
    - 截止时间基于单调时钟持续计时（含模型思考阶段），时钟倒退或非有限值直接冻结为 ``clock_invalid``；
    - 同一 ``call_id`` 重复提交不会重置额度，而是拒绝并返回 ``duplicate_call_identity``。
    """

    def __init__(
        self,
        *,
        max_calls: int,
        timeout_ms: int,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if type(max_calls) is not int or not 0 <= max_calls <= 10_000:
            raise InputInvalidError("max_calls must be an integer in [0, 10000]")
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 3_600_000:
            raise InputInvalidError("timeout_ms must be an integer in [1, 3600000]")
        self._clock: Callable[[], float] = clock if clock is not None else (lambda: time.monotonic() * 1000.0)
        now = float(self._clock())
        if not math.isfinite(now):
            raise InputInvalidError("budget clock returned a non-finite value")
        self._last_now = now
        self._deadline = now + float(timeout_ms)
        self._limit = max_calls
        self._calls: dict[str, str] = {}
        self._reason: str | None = None
        self._finished = False
        self._admitted = 0
        self._rejected = 0
        self._succeeded = 0
        self._failed = 0

    def expire(self) -> str | None:
        if self._reason is not None:
            return self._reason
        now = float(self._clock())
        if not math.isfinite(now) or now < self._last_now:
            self._reason = "clock_invalid"
        elif now >= self._deadline:
            self._reason = "time_budget_exhausted"
        self._last_now = now
        return self._reason

    def remaining_ms(self) -> int:
        if self.expire() is not None:
            return 0
        return max(0, math.ceil(self._deadline - self._last_now))

    def admit(self, call_id: str) -> dict[str, Any]:
        """在工具执行前同步检查并预留一次调用配额。"""
        self.expire()
        if self._reason is None:
            if not isinstance(call_id, str) or not call_id.strip() or len(call_id) > 512:
                self._reason = "missing_call_identity"
            elif call_id in self._calls:
                self._reason = "duplicate_call_identity"
            elif len(self._calls) >= self._limit:
                self._reason = "call_budget_exhausted"
        if self._reason is not None:
            self._rejected += 1
            return {"allowed": False, "reason": self._reason}
        self._calls[call_id] = "pending"
        self._admitted += 1
        return {"allowed": True}

    def settle(self, call_id: str, *, failed: bool = False) -> bool:
        """结算一笔 ``pending`` 状态的预留调用；失败不退还配额。"""
        if self._calls.get(call_id) != "pending":
            return False
        self._calls[call_id] = "failed" if failed else "succeeded"
        if failed:
            self._failed += 1
        else:
            self._succeeded += 1
        if self._finished:
            self._calls.pop(call_id, None)
        return True

    def finish(self) -> None:
        """结束当前 Run，冻结后续新调用。"""
        self.expire()
        if self._reason is None:
            self._reason = "run_finished"
        self._finished = True
        for cid in [k for k, v in self._calls.items() if v != "pending"]:
            self._calls.pop(cid, None)

    def snapshot(self) -> dict[str, Any]:
        return {
            "admitted": self._admitted,
            "rejected": self._rejected,
            "pending": self._admitted - self._succeeded - self._failed,
            "succeeded": self._succeeded,
            "failed": self._failed,
            "stop_reason": self._reason,
        }


_CHECKPOINT_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,79}$")
_CHECKPOINT_HASH_RE = re.compile(r"^[a-f0-9]{64}$")
_CHECKPOINT_ARTIFACT_RE = re.compile(r"^[a-f0-9]{32}\.[a-z0-9]{1,10}$")
_CHECKPOINT_SUFFIX_RE = re.compile(r"^\.[a-z0-9]{1,10}$")


def _sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def artifact_fingerprint(
    parameters: Mapping[str, Any],
    inputs: Sequence[pathlib.Path | str] = (),
) -> str:
    """对参数字典与输入文件字节内容（而非 mtime）计算确定性 SHA-256 指纹。"""
    if not isinstance(parameters, Mapping):
        raise InputInvalidError("parameters must be a mapping")
    digests: list[str] = []
    for raw_path in inputs:
        p = pathlib.Path(raw_path)
        if not p.is_file():
            raise InputInvalidError(f"checkpoint input file not found: {p}")
        digests.append(_sha256_file(p))
    try:
        encoded = json.dumps(
            {"parameters": dict(parameters), "inputs": digests},
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise InputInvalidError(f"parameters must be JSON-serializable without NaN/Inf: {exc}") from exc
    return hashlib.sha256(encoded).hexdigest()


@contextmanager
def _atomic_artifact_stage(destination: pathlib.Path):
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".checkpoint-", suffix=destination.suffix, dir=destination.parent)
    os.close(fd)
    temporary = pathlib.Path(tmp_name)
    try:
        yield temporary
        if temporary.is_symlink() or not temporary.is_file() or temporary.stat().st_size == 0:
            raise ContractViolationError("checkpoint step produced no regular non-empty artifact")
        with temporary.open("r+b") as out:
            os.fsync(out.fileno())
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


class ArtifactCheckpoints:
    """可重放本地文件产出步骤的独占写锁检查点管理器。

    特性：
    - 进入上下文获取 OS 级非阻塞独占文件锁（防止并发写损坏清单）；
    - 执行前与提交前两次核验输入指纹，检测执行期间输入被篡改；
    - 复用时校验产物非符号链接、非空且 SHA-256 与提交记录一致。
    仅用于可重放本地计算，不用于付费 API 或外部发布。
    """

    def __init__(self, directory: pathlib.Path | str) -> None:
        self.directory = pathlib.Path(directory).resolve()
        self._lock_fh: Any = None
        self._manifest: dict[str, Any] | None = None

    def __enter__(self) -> ArtifactCheckpoints:
        if self._lock_fh is not None:
            raise ContractViolationError("checkpoint context is already open")
        self.directory.mkdir(parents=True, exist_ok=True)
        lock_fh = (self.directory / "writer.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                lock_fh.seek(0, os.SEEK_END)
                if lock_fh.tell() == 0:
                    lock_fh.write(b"0")
                    lock_fh.flush()
                lock_fh.seek(0)
                msvcrt.locking(lock_fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            lock_fh.close()
            raise ContractViolationError("cannot acquire checkpoint writer lock") from exc
        self._lock_fh = lock_fh
        try:
            manifest_path = self.directory / "checkpoints.json"
            if manifest_path.exists():
                try:
                    data = json.loads(manifest_path.read_text(encoding="utf-8"))
                except (ValueError, UnicodeError) as exc:
                    raise ContractViolationError("damaged checkpoint manifest") from exc
            else:
                data = {"schema": 1, "steps": {}}
            self._validate_manifest(data)
            self._manifest = data
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *args: Any) -> None:
        if self._lock_fh is not None:
            self._lock_fh.close()
            self._lock_fh = None
        self._manifest = None

    @staticmethod
    def _validate_manifest(data: Any) -> None:
        if (
            not isinstance(data, dict)
            or type(data.get("schema")) is not int
            or data["schema"] != 1
            or not isinstance(data.get("steps"), dict)
        ):
            raise ContractViolationError("unsupported or damaged checkpoint manifest")
        for key, record in data["steps"].items():
            if (
                not isinstance(key, str)
                or not _CHECKPOINT_KEY_RE.fullmatch(key)
                or not isinstance(record, dict)
                or any(not isinstance(record.get(f), str) for f in ("fingerprint", "sha256", "artifact"))
                or not _CHECKPOINT_HASH_RE.fullmatch(record["fingerprint"])
                or not _CHECKPOINT_HASH_RE.fullmatch(record["sha256"])
                or not _CHECKPOINT_ARTIFACT_RE.fullmatch(record["artifact"])
            ):
                raise ContractViolationError(f"damaged checkpoint record for step {key!r}")

    def run(
        self,
        key: str,
        input_fingerprint: Callable[[], str],
        produce: Callable[[pathlib.Path], None],
        *,
        suffix: str = ".bin",
    ) -> tuple[pathlib.Path, bool]:
        """复用已校验产物或执行一次本地产出步骤，返回 ``(artifact_path, reused)``。"""
        if self._lock_fh is None or self._manifest is None:
            raise ContractViolationError("checkpoint writer lock is not held")
        if not isinstance(key, str) or not _CHECKPOINT_KEY_RE.fullmatch(key):
            raise InputInvalidError(f"invalid checkpoint step key: {key!r}")
        if not isinstance(suffix, str) or not _CHECKPOINT_SUFFIX_RE.fullmatch(suffix):
            raise InputInvalidError(f"invalid checkpoint artifact suffix: {suffix!r}")

        signature = input_fingerprint()
        if not isinstance(signature, str) or not _CHECKPOINT_HASH_RE.fullmatch(signature):
            raise InputInvalidError("input_fingerprint() must return a 64-char lowercase hex SHA-256")

        previous = self._manifest["steps"].get(key)
        if previous and previous["fingerprint"] == signature and previous["artifact"].endswith(suffix):
            artifact = self.directory / previous["artifact"]
            if artifact.is_symlink():
                raise ContractViolationError("checkpoint artifact must not be a symlink")
            if (
                artifact.is_file()
                and artifact.stat().st_size > 0
                and _sha256_file(artifact) == previous["sha256"]
                and input_fingerprint() == signature
            ):
                return artifact, True

        artifact = self.directory / (uuid.uuid4().hex + suffix)
        with _atomic_artifact_stage(artifact) as temporary:
            produce(temporary)
            if input_fingerprint() != signature:
                raise ContractViolationError("inputs changed during execution; checkpoint not committed")
        record = {
            "fingerprint": signature,
            "artifact": artifact.name,
            "sha256": _sha256_file(artifact),
        }
        self._manifest["steps"][key] = record
        write_json(self.directory / "checkpoints.json", self._manifest)
        return artifact, False


EXTERNAL_EFFECT_STATES = frozenset({"completed", "retryable", "conflict", "unknown"})
EXTERNAL_RECEIPT_STATUSES = frozenset({"completed", "failed", "not_executed", "in_progress", "unknown"})


def _parse_optional_utc(value: Any, field: str) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return parse_datetime_to_utc(value, default_tz="UTC")
    if isinstance(value, str):
        return parse_as_of(value)
    raise InputInvalidError(f"{field} must be an ISO-8601 string, datetime, or None, got: {value!r}")


def reconcile_external_effect(
    intent: Mapping[str, Any],
    observations: Sequence[Mapping[str, Any]],
    *,
    dedupe_contract: Mapping[str, Any] | None = None,
    as_of: str | datetime | None = None,
) -> dict[str, Any]:
    """在外部动作结果不明时，结合外部回执与幂等合约判定状态及是否可安全重试。

    输入：
        - ``intent``：待核验动作意图，必填 ``operation_key``、``target_scope``、``payload_digest``（均为非空字符串）。
        - ``observations``：外部系统采集的回执序列，每项必填 ``receipt_id``、``operation_key``、
          ``target_scope`` 与 ``status``（属于 ``EXTERNAL_RECEIPT_STATUSES``），可选 ``payload_digest`` 与 ``observed_at``。
        - ``dedupe_contract``：可选接收方幂等合约，含 ``supported``（默认 ``True``）、``scope``、
          ``expires_at``（半开语义 ``as_of < expires_at`` 有效）及 ``never_expires``（默认 ``False``）。
        - ``as_of``：显式评估时刻（ISO-8601 字符串或 ``datetime``）；不读取系统时钟。
    输出：
        ``{"state", "reason", "receipt_ids", "reuse_same_key"}``：
        - ``state`` 为 ``completed`` / ``retryable`` / ``conflict`` / ``unknown``；
        - ``receipt_ids`` 为相关回执 ID 的升序去重列表；
        - ``reuse_same_key`` 指示重试时是否必须或建议沿用原 ``operation_key``。
    副作用：无（纯计算，不发起网络请求、不执行重试、不读取时钟、不修改输入）。
    失败：输入结构、字段类型、枚举值或时间格式无效时抛 ``InputInvalidError``。
    """
    if not isinstance(intent, Mapping):
        raise InputInvalidError("intent must be a mapping")
    operation_key = _validate_non_empty_str(intent.get("operation_key"), "intent.operation_key")
    target_scope = _validate_non_empty_str(intent.get("target_scope"), "intent.target_scope")
    payload_digest = _validate_non_empty_str(intent.get("payload_digest"), "intent.payload_digest")

    if isinstance(observations, (str, bytes)) or not isinstance(observations, Sequence):
        raise InputInvalidError("observations must be a sequence of mappings")

    as_of_dt = _parse_optional_utc(as_of, "as_of")

    # 校验 dedupe_contract 结构
    contract_supported = False
    contract_scope: str | None = None
    contract_expires_dt: datetime | None = None
    contract_never_expires = False
    if dedupe_contract is not None:
        if not isinstance(dedupe_contract, Mapping):
            raise InputInvalidError("dedupe_contract must be a mapping or None")
        raw_supported = dedupe_contract.get("supported", True)
        if not isinstance(raw_supported, bool):
            raise InputInvalidError("dedupe_contract.supported must be a bool")
        contract_supported = raw_supported
        if contract_supported:
            raw_scope = dedupe_contract.get("scope")
            if raw_scope is not None:
                contract_scope = _validate_non_empty_str(raw_scope, "dedupe_contract.scope")
            raw_never = dedupe_contract.get("never_expires", False)
            if not isinstance(raw_never, bool):
                raise InputInvalidError("dedupe_contract.never_expires must be a bool")
            contract_never_expires = raw_never
            contract_expires_dt = _parse_optional_utc(
                dedupe_contract.get("expires_at"), "dedupe_contract.expires_at"
            )

    def _evaluate_dedupe_contract() -> tuple[bool, str]:
        if dedupe_contract is None:
            return False, "no_dedupe_contract"
        if not contract_supported:
            return False, "dedupe_not_supported"
        if contract_scope is None:
            return False, "dedupe_scope_missing"
        if contract_scope != target_scope:
            return False, "dedupe_scope_mismatch"
        if contract_never_expires:
            return True, "protected_by_dedupe_contract"
        if contract_expires_dt is None or as_of_dt is None:
            return False, "dedupe_window_unknown"
        if as_of_dt < contract_expires_dt:
            return True, "protected_by_dedupe_contract"
        return False, "dedupe_contract_expired"

    relevant: list[dict[str, Any]] = []
    seen_by_receipt_id: dict[str, tuple[str, str | None]] = {}
    conflicting_duplicate_ids: set[str] = set()

    for idx, obs in enumerate(observations):
        if not isinstance(obs, Mapping):
            raise InputInvalidError(f"observations[{idx}] must be a mapping")
        receipt_id = _validate_non_empty_str(obs.get("receipt_id"), f"observations[{idx}].receipt_id")
        obs_key = _validate_non_empty_str(obs.get("operation_key"), f"observations[{idx}].operation_key")
        obs_scope = _validate_non_empty_str(obs.get("target_scope"), f"observations[{idx}].target_scope")
        status = obs.get("status")
        if not isinstance(status, str) or status not in EXTERNAL_RECEIPT_STATUSES:
            raise InputInvalidError(
                f"observations[{idx}].status must be one of {sorted(EXTERNAL_RECEIPT_STATUSES)}, got: {status!r}"
            )
        raw_digest = obs.get("payload_digest")
        obs_digest: str | None = None
        if raw_digest is not None:
            obs_digest = _validate_non_empty_str(raw_digest, f"observations[{idx}].payload_digest")
        _parse_optional_utc(obs.get("observed_at"), f"observations[{idx}].observed_at")

        if obs_key != operation_key or obs_scope != target_scope:
            continue

        fingerprint = (status, obs_digest)
        prev = seen_by_receipt_id.get(receipt_id)
        if prev is not None:
            if prev != fingerprint:
                conflicting_duplicate_ids.add(receipt_id)
            continue
        seen_by_receipt_id[receipt_id] = fingerprint
        relevant.append(
            {
                "receipt_id": receipt_id,
                "status": status,
                "payload_digest": obs_digest,
            }
        )

    if conflicting_duplicate_ids:
        return {
            "state": "conflict",
            "reason": "conflicting_duplicate_receipt",
            "receipt_ids": sorted(conflicting_duplicate_ids),
            "reuse_same_key": False,
        }

    mismatched_digest_ids = sorted(
        item["receipt_id"]
        for item in relevant
        if item["payload_digest"] is not None and item["payload_digest"] != payload_digest
    )
    if mismatched_digest_ids:
        return {
            "state": "conflict",
            "reason": "payload_digest_mismatch",
            "receipt_ids": mismatched_digest_ids,
            "reuse_same_key": False,
        }

    completed_ids = sorted(item["receipt_id"] for item in relevant if item["status"] == "completed")
    failed_ids = sorted(item["receipt_id"] for item in relevant if item["status"] == "failed")
    not_executed_ids = sorted(item["receipt_id"] for item in relevant if item["status"] == "not_executed")
    in_progress_ids = sorted(item["receipt_id"] for item in relevant if item["status"] == "in_progress")
    unknown_ids = sorted(item["receipt_id"] for item in relevant if item["status"] == "unknown")

    if completed_ids and (failed_ids or not_executed_ids or in_progress_ids):
        return {
            "state": "conflict",
            "reason": "conflicting_receipt_statuses",
            "receipt_ids": sorted(set(completed_ids + failed_ids + not_executed_ids + in_progress_ids)),
            "reuse_same_key": False,
        }

    if completed_ids:
        return {
            "state": "completed",
            "reason": "terminal_completed_receipt",
            "receipt_ids": completed_ids,
            "reuse_same_key": False,
        }

    if in_progress_ids:
        return {
            "state": "unknown",
            "reason": "execution_in_progress",
            "receipt_ids": in_progress_ids,
            "reuse_same_key": False,
        }

    dedupe_ok, dedupe_reason = _evaluate_dedupe_contract()

    if (not_executed_ids or failed_ids) and not unknown_ids:
        reason = "confirmed_terminal_failure" if failed_ids else "confirmed_not_executed"
        return {
            "state": "retryable",
            "reason": reason,
            "receipt_ids": sorted(set(not_executed_ids + failed_ids)),
            "reuse_same_key": dedupe_ok,
        }

    if dedupe_ok:
        return {
            "state": "retryable",
            "reason": dedupe_reason,
            "receipt_ids": sorted(set(unknown_ids + not_executed_ids + failed_ids)),
            "reuse_same_key": True,
        }

    return {
        "state": "unknown",
        "reason": dedupe_reason,
        "receipt_ids": sorted(set(unknown_ids + not_executed_ids + failed_ids)),
        "reuse_same_key": False,
    }


__all__ = [
    "TASK_STATUSES",
    "WORKER_RESULT_STATUSES",
    "DISPATCH_MODES",
    "EXTERNAL_EFFECT_STATES",
    "EXTERNAL_RECEIPT_STATUSES",
    "validate_task_dag",
    "find_ready_tasks",
    "TaskLedger",
    "EventLog",
    "step_key",
    "StepMemo",
    "build_dispatch_envelope",
    "build_worker_result",
    "DecisionStore",
    "create_task_worktree",
    "inspect_worktree_state",
    "remove_task_worktree",
    "detect_branch_overlaps",
    "check_merge_cleanliness",
    "validate_scope_isolation",
    "verify_worktree_scope",
    "detect_orchestration_stall",
    "ManifestCache",
    "snapshot_workspace_manifest",
    "diff_workspace_manifests",
    "RepeatCallGuard",
    "ToolBudget",
    "artifact_fingerprint",
    "ArtifactCheckpoints",
    "reconcile_external_effect",
]

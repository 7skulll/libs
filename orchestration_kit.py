"""libs/orchestration_kit.py — 多 Agent 与长程运行 Agent 编排原语（仅依赖标准库/libs.core，Worktree 操作需要 git）。

提供：
1. 任务 DAG 校验与跨 Session 租约账本（validate_task_dag / find_ready_tasks / TaskLedger）；
2. 不可变事件事实日志与步级幂等缓存（EventLog / step_key / StepMemo）；
3. 干净交接信封与决策门禁（build_dispatch_envelope / build_worker_result / DecisionStore）；
4. Git Worktree 物理隔离生命周期管理（create_task_worktree / inspect_worktree_state / remove_task_worktree）。
"""
from __future__ import annotations

import copy
import heapq
import pathlib
import re
import subprocess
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


__all__ = [
    "TASK_STATUSES",
    "WORKER_RESULT_STATUSES",
    "DISPATCH_MODES",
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
]

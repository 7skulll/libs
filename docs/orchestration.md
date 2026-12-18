# 多 Agent 与长程编排领域说明

公开入口位于 `libs.orchestration_kit`。用于多 Agent 任务 DAG 调度、跨 Session 租约账本、幂等事件日志与步级缓存、干净交接信封、决策门禁以及 Git Worktree 物理隔离。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 任务 DAG 与租约账本

`validate_task_dag()` 检查重复 ID、缺失依赖与循环依赖，返回确定性拓扑排序。`find_ready_tasks()` 找出前置依赖全为 `done` 且自身为 `pending` 的可并行任务。

`TaskLedger` 管理跨 Session 状态机（`pending` / `in_progress` / `waiting_decision` / `done` / `failed` / `blocked`）：
- `claim()` 原子认领并签发 `dispatch_id` 与租约到期时间；同一有效租约内拒绝重复认领；
- `heartbeat()` 校验 `dispatch_id` 后续期租约；`reclaim_expired()` 回收超时失联任务；
- `fail(..., max_retries=2)` 未超上限时退回 `pending`，超限自动熔断为 `blocked`；
- 传入 `state_path` 时每次变更通过 `libs.core.write_json` 原子落盘，新 Session 只需传入同一 `state_path` 即可续跑。

相关入口为 `validate_task_dag`、`find_ready_tasks`、`TaskLedger`。

## 事件日志与步级幂等

`EventLog` 基于 `libs.core.append_jsonl` 追加不可变事实事件：传入 `request_id` 时若已写入则直接返回原事件（幂等）；`derive_task_states()` 可从事实日志确定性推导出各任务最新状态。

`StepMemo` 配合 `step_key()` 为昂贵调用（如 LLM 生成、外部写入）缓存结构化结果，崩溃重试先查命中，避免重复计费或重复副作用。

相关入口为 `EventLog`、`step_key`、`StepMemo`。

## 交接信封与决策门禁

`build_dispatch_envelope()` 与 `build_worker_result()` 约定多 Agent 之间的结构化派单与回执边界：派单只传目标、验收条件、工作区与权限模式（`read_only` / `read_write`），回执只传客观产物、检查结果与验证缺口。

`DecisionStore` 管理人工或协调者决策门禁（`open_gate` / `resolve_gate` / `list_pending`），未裁决前保持 `pending`，已裁决门禁禁止重复覆盖。可与 `TaskLedger.mark_waiting_decision()` / `resume_from_decision()` 配合使用。

相关入口为 `build_dispatch_envelope`、`build_worker_result`、`DecisionStore`。

## Git Worktree 隔离

多 Agent 并行改代码时，为每个 `task_id` 分配独立分支与 `git worktree`，避免工作目录与 Git 索引踩踏。该组能力依赖 PATH 中的 `git` 命令。

- `create_task_worktree()` 校验安全 `task_id`（防路径穿越）并创建隔离分支与目录；
- `inspect_worktree_state()` 只读检查工作区是否干净（staged / unstaged / untracked）、当前 HEAD 及相对 `base_ref` 的变更文件；
- `remove_task_worktree()` 默认在存在未提交改动时拒绝删除（抛 `ContractViolationError`），显式传入 `force=True` 才强制清理；
- `detect_branch_overlaps()` 只读找出多个并行分支同时改动到的重叠文件；
- `check_merge_cleanliness()` 使用 `git merge-tree --write-tree` 只读预检合并冲突（不修改工作区或索引，要求 Git >= 2.38）。

相关入口为 `create_task_worktree`、`inspect_worktree_state`、`remove_task_worktree`、`detect_branch_overlaps`、`check_merge_cleanliness`。

## 文件所有权与停滞检测

- `validate_scope_isolation()` 在派单前检查多个并行任务声明的 `owned_paths`（目录/文件/glob）是否互相重叠；
- `verify_worktree_scope()` 在交付后核对 Worker 实际改动路径是否越界；
- `detect_orchestration_stall()` 结合 `TaskLedger.snapshot()` 与 `EventLog.replay()`，确定性识别全局死锁（`global_deadlock`）、任务超时停滞（`task_idle`）和连续重复报错循环（`repeated_failure_loop`）。

相关入口为 `validate_scope_isolation`、`verify_worktree_scope`、`detect_orchestration_stall`。

## 公开接口

- `validate_task_dag(tasks) -> list[str]` — DAG 校验与确定性拓扑排序
- `find_ready_tasks(tasks, statuses) -> list[str]` — 计算当前可并行派发的任务
- `TaskLedger(tasks=None, *, state_path=None)` — 跨 Session 任务账本、租约认领、心跳续期、超时回收与重试熔断
- `EventLog(log_path)` — 幂等 JSONL 事件日志（`append` / `replay` / `derive_task_states`）
- `step_key(task_id, step_name, payload) -> str` / `StepMemo(store_path)` — 步级确定性幂等键与结果缓存
- `build_dispatch_envelope(...) -> dict` / `build_worker_result(...) -> dict` — 标准派单与回执信封
- `DecisionStore(store_path=None)` — 决策门禁管理（`open_gate` / `resolve_gate` / `list_pending` / `get_gate`）
- `create_task_worktree(repo_root, task_id, *, base_ref="HEAD", worktree_root=None, branch_prefix="agent/") -> dict` — 创建任务隔离 worktree 与分支
- `inspect_worktree_state(worktree_path, *, base_ref=None) -> dict` — 只读检查 worktree 洁净度与相对基线改动
- `remove_task_worktree(repo_root, worktree_path, *, delete_branch=False, force=False) -> dict` — 安全清理任务 worktree 与可选分支
- `detect_branch_overlaps(repo_root, branches, *, base_ref="HEAD") -> dict` — 多分支重叠改动文件预警
- `check_merge_cleanliness(repo_root, source_ref, target_ref="HEAD") -> dict` — 只读合并冲突预检（`git merge-tree`）
- `validate_scope_isolation(task_scopes) -> dict` / `verify_worktree_scope(changed_paths, owned_paths) -> dict` — 派单前所有权隔离检查与交付后越界校验
- `detect_orchestration_stall(ledger_snapshot, events, *, now=None, idle_seconds=900.0, repeat_threshold=3) -> dict` — 死锁、任务停滞与重复失败循环检测
- `reconcile_external_effect(intent, observations, *, dedupe_contract=None, as_of=None) -> dict` — 外部动作结果不明时按回执与幂等合约判定已完成、可重试、冲突或未知（`EXTERNAL_EFFECT_STATES` / `EXTERNAL_RECEIPT_STATUSES` 为合法枚举集合）

## 组合示例

### 多 Agent：认领任务 → 步级幂等缓存 → 决策门禁 → 客观回执落盘

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from libs.orchestration_kit import (
    DecisionStore,
    EventLog,
    StepMemo,
    TaskLedger,
    build_dispatch_envelope,
    build_worker_result,
    step_key,
)

with TemporaryDirectory() as directory:
    root = Path(directory)
    ledger = TaskLedger(
        [{"task_id": "t1", "depends_on": []}, {"task_id": "t2", "depends_on": ["t1"]}],
        state_path=root / "ledger.json",
    )
    log = EventLog(root / "events.jsonl")
    memo = StepMemo(root / "memo.json")
    gates = DecisionStore(root / "gates.json")

    claimed = ledger.claim("t1", "worker-a", now="2026-12-12T00:00:00Z")
    envelope = build_dispatch_envelope(
        "t1",
        claimed["dispatch_id"],
        goal="生成接口草案",
        acceptance_criteria=["单测通过"],
        mode="read_write",
    )
    log.append("task_claimed", envelope, request_id="claim-t1-1", task_id="t1", dispatch_id=claimed["dispatch_id"])

    key = step_key("t1", "draft_schema", {"version": 1})
    if memo.get(key) is None:
        memo.record(key, {"schema": "v1"})

    gate = gates.open_gate("t1", claimed["dispatch_id"], question="保留旧字段？", options=["保留", "移除"])
    gates.resolve_gate(gate["gate_id"], decision="保留", resolved_by="maintainer")

    result = build_worker_result("t1", claimed["dispatch_id"], status="done", summary="已完成草案")
    ledger.complete("t1", claimed["dispatch_id"], result, now="2026-12-12T00:10:00Z")
    assert ledger.ready_tasks() == ["t2"]
```

## 增量工作区清单与单 Run 防循环守卫

- `ManifestCache`、`snapshot_workspace_manifest(root, *, cache=None, max_files=50_000, max_hash_bytes=2GB) -> dict`、`diff_workspace_manifests(before, after) -> dict`：对非 Git 目录生成有界、防符号链接逃逸的 SHA-256 文件清单，按 `(dev, ino, size, mtime_ns, ctime_ns)` 复用未变文件摘要；仅在完整扫描下断言新增/删除，扫描期竞态修改显式记入 `issues`。
- `RepeatCallGuard(limit=3, stop_after=2)`：统计单次 run 内部连续相同工具调用，第 `limit` 次拒绝并附带上次结果摘要，累计拒绝达 `stop_after` 时要求终止；一旦发生成功的写操作（`mutates_workspace=True` 且无错、非 `outcome_unknown`），立即重置该 run 的计数，避免把“改代码后重跑测试”误判为死循环。

## 同步预留工具预算与文件产物检查点

- `ToolBudget(*, max_calls, timeout_ms, clock=None)`：单 Run 同步预留式调用配额与单调截止时间账本。每次工具执行前调用 `admit(call_id)` 预留额度，失败或策略否决不退还；重复 `call_id` 拒批（`duplicate_call_identity`）；单调时钟超期或倒退冻结为 `time_budget_exhausted` / `clock_invalid`。纯内存无外部 I/O。
- `artifact_fingerprint(parameters, inputs=()) -> str` / `ArtifactCheckpoints(directory)`：面向可重放本地文件产出步骤的独占写锁检查点管理器。进入上下文获取 OS 非阻塞文件锁，执行前与提交前两次校验输入指纹，复用时验证产物非符号链接且 SHA-256 完整，避免静默复用脏产物。

## 外部动作回执对账与重试判定

`EventLog` 与 `StepMemo` 只管理本地事实与缓存。当外部动作（如内容发布、工单提交、外部 API 写入）可能已执行但 Worker 丢失回包时，使用 `reconcile_external_effect()` 结合外部系统采集的回执与幂等合约作出保守判定：

- **纯计算、无 I/O**：不发起网络请求、不执行重试、不读取系统时钟（依赖 `expires_at` 时必须显式传入 `as_of`），不修改输入。
- **冲突单列（`conflict`）**：同 `operation_key` 对应不同 `payload_digest`、同一 `receipt_id` 内容矛盾、或同时存在 `completed` 与 `failed`/`not_executed`/`in_progress` 回执时，一律报冲突并禁止重试。
- **无回执不等于未执行**：`observations` 为空或包含 `unknown` 时，只有 `dedupe_contract` 明确声明支持、作用域精确匹配且处于有效期（半开区间 `as_of < expires_at`，或 `never_expires=True`）时，才返回 `state="retryable"` 且 `reuse_same_key=True`（要求沿用原键）；其余情况保留 `state="unknown"`。
- **明确未执行或终态失败**：所有相关回执均为 `not_executed` 或 `failed` 时返回 `retryable`；存在 `in_progress` 时返回 `unknown`。

```python
from libs.orchestration_kit import reconcile_external_effect

intent = {
    "operation_key": "publish-2026-12-18-01",
    "target_scope": "zhihu:article",
    "payload_digest": "sha256:abc123",
}
contract = {
    "supported": True,
    "scope": "zhihu:article",
    "expires_at": "2026-12-18T06:00:00Z",
}
res = reconcile_external_effect(intent, [], dedupe_contract=contract, as_of="2026-12-18T05:30:00Z")
assert res["state"] == "retryable" and res["reuse_same_key"] is True

expired = reconcile_external_effect(intent, [], dedupe_contract=contract, as_of="2026-12-18T06:00:00Z")
assert expired["state"] == "unknown" and expired["reason"] == "dedupe_contract_expired"
```

[查看 orchestration_kit 实现](../orchestration_kit.py)

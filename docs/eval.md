# AI 评测与配对统计领域说明

公开入口位于 `libs.eval_kit`。用于模型、Prompt 或 Agent Harness A/B 评测中的样本严格配对、覆盖完整性审计与确定性配对置信区间估计。纯 Python 标准库实现，零 SciPy/NumPy 依赖。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 配对对齐与置信区间

- `align_eval_cases()` 按 `case_id` 及 `protocol_fields`（默认 `dataset_version`、`protocol`）严格配对基线与候选结果：缺失样本、缺失/非有限分值、协议不一致及重复键均单独列出且不混入 `pairs`，**绝不将缺失静默补 0**。
- `paired_delta_interval()` 参考 SciPy `stats.bootstrap(..., paired=True)` 语义，使用固定 `seed` 对同一批样本对索引做重采样，计算均值差分（`candidate - baseline`）及置信区间；样本数低于 `min_pairs` 时保守返回 `verdict="insufficient_data"`，并在 `diagnostics` 中标出小样本或零方差提醒。

相关入口为 `align_eval_cases`、`paired_delta_interval`。

## 提示前缀漂移诊断

`fingerprint_request()` 与 `ReplayCassette` 只能回答「哪个顶层组件漂移」，无法回答「公共前缀到第几块为止、第一个变化出现在哪个区域」。`diff_prompt_prefix()` 补上这一层：调用方用同一 tokenizer、模板和对齐协议把两次已渲染请求切成有序块并给出摘要，本接口比较这些摘要并定位首个变化区域。

- 每块需要 `digest`（非空摘要），可选 `region`（如 `system`、`tools`、`messages[0]`）与 `tokens`（`1..block_size`，缺省视为满块）。`region` 只用于报告位置，不参与比较：同样的 token 被重新标注不影响前缀复用。
- `shared_blocks` 是摘要相同的连续前缀块数；`shared_full_blocks` 只累计其中的满块——前缀缓存只复用完整块，遇到非满块即停止累计。`shared_tokens` 在块声明了 `tokens` 时按声明求和，否则按 `block_size` 推算。
- `first_divergence` 给出首个不同块的下标、原因（`digest_mismatch` / `missing_in_after` / `missing_in_before`）与两侧块证据；两侧完全一致时为 `None`。
- `identity_fields` 指定要比较的身份字段（建议包含模型版本、适配器、tokenizer 与模板标识）：取值不同记入 `incompatible`，任一侧缺失记入 `unknown`。`incompatible` 非空时 `shared_full_blocks` 与 `shared_tokens` 归零，避免被误当作可复用前缀。
- 本接口只比较调用方提供的块摘要，不代表托管端真实序列化，不做 token 级命中断言；相同前缀仍可能因淘汰、路由或隔离而未命中。`unknown` 非空时结果仅代表「按已提供证据」的比较。

## 公开接口

- `align_eval_cases(baseline, candidate, *, expected_keys=None, key_field="case_id", score_field="score", protocol_fields=("dataset_version", "protocol")) -> dict` — 严格配对 A/B 评测样本并输出覆盖与异常诊断
- `paired_delta_interval(pairs, *, seed=0, resamples=2000, confidence=0.95, min_pairs=5) -> dict` — 固定随机种子的配对 bootstrap 均值差分、置信区间、胜负统计与保守结论
- `wilson_interval(successes, total, *, z=1.96) -> tuple[float, float] | None` — 单个二元通过率的 Wilson 得分区间
- `newcombe_diff_interval(baseline_successes, baseline_total, candidate_successes, candidate_total, *, z=1.96) -> dict` — 两独立臂二元通过率差的 Newcombe 混合得分区间
- `compare_binary_arms(baseline_verdicts, candidate_verdicts, *, planned=None, improve_threshold=0.0, regress_threshold=0.0, z=1.96) -> dict` — 显式分离 `missing`、`infra_error`、`inconclusive` 的两臂重复试验统计与方向判定
- `canonical_sha256(value) -> str` / `freeze_protocol(protocol) -> dict` / `verify_protocol(document) -> bool` — 评测预登记协议防篡改哈希冻结与校验（篡改抛 `ContractViolationError`）
- `fingerprint_request(request, *, ignore_fields=...) -> dict[str, str]` / `ReplayCassette` — 剔除非语义字段的严格漂移检测录制/回放盒（漂移或耗尽抛 `ContractViolationError`）
- `diff_prompt_prefix(before, after, *, block_size, identity_fields=()) -> dict` — 两次已渲染请求的有序块前缀差分，输出 `shared_blocks`、`shared_full_blocks`、`shared_tokens`、`first_divergence`、`incompatible` 与 `unknown`
- `compute_ir_metrics(ranked_ids, relevant_ids, *, k) -> dict | None` — 二元检索排序指标（Precision@K / Recall@K / Hit@K / MRR / NDCG@K）
- `compute_judgment_coverage(ranked_ids, positive_ids, *, negative_ids=(), judgment_scope="full", k) -> dict` — 局部/全量标注覆盖率与已标注精确率
- `summarize_rag_eval(records, *, k) -> dict` — 汇总 RAG 评测的 IR 均值、拒答正确率（`refusal_correct`）与误拒率（`false_refusals`）

## 组合示例

```python
from libs.eval_kit import align_eval_cases, paired_delta_interval

baseline = [{"case_id": f"q{i}", "score": 0.5, "dataset_version": "v1"} for i in range(6)]
candidate = [{"case_id": f"q{i}", "score": 0.8, "dataset_version": "v1"} for i in range(6)]

aligned = align_eval_cases(baseline, candidate)
assert aligned["coverage"]["is_complete"] is True
stats = paired_delta_interval(aligned["pairs"], seed=42, resamples=500)
assert stats["verdict"] == "candidate_better"
```

```python
from libs.eval_kit import diff_prompt_prefix

before = {
    "identity": {"model": "m1", "tokenizer": "t1"},
    "blocks": [
        {"digest": "s1", "region": "system", "tokens": 16},
        {"digest": "t1", "region": "tools", "tokens": 16},
        {"digest": "u1", "region": "messages[0]", "tokens": 16},
    ],
}
after = {
    "identity": {"model": "m1", "tokenizer": "t1"},
    "blocks": [
        {"digest": "s1", "region": "system", "tokens": 16},
        {"digest": "t1", "region": "tools", "tokens": 16},
        {"digest": "u2", "region": "messages[0]", "tokens": 16},
    ],
}

report = diff_prompt_prefix(before, after, block_size=16, identity_fields=["model", "tokenizer"])
assert report["shared_full_blocks"] == 2
assert report["shared_tokens"] == 32
assert report["first_divergence"]["index"] == 2
assert report["first_divergence"]["reason"] == "digest_mismatch"
assert report["incompatible"] == []
```

[查看 eval_kit 实现](../eval_kit.py)

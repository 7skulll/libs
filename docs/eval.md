# AI 评测与配对统计领域说明

公开入口位于 `libs.eval_kit`。用于模型、Prompt 或 Agent Harness A/B 评测中的样本严格配对、覆盖完整性审计与确定性配对置信区间估计。纯 Python 标准库实现，零 SciPy/NumPy 依赖。环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 配对对齐与置信区间

- `align_eval_cases()` 按 `case_id` 及 `protocol_fields`（默认 `dataset_version`、`protocol`）严格配对基线与候选结果：缺失样本、缺失/非有限分值、协议不一致及重复键均单独列出且不混入 `pairs`，**绝不将缺失静默补 0**。
- `paired_delta_interval()` 参考 SciPy `stats.bootstrap(..., paired=True)` 语义，使用固定 `seed` 对同一批样本对索引做重采样，计算均值差分（`candidate - baseline`）及置信区间；样本数低于 `min_pairs` 时保守返回 `verdict="insufficient_data"`，并在 `diagnostics` 中标出小样本或零方差提醒。

相关入口为 `align_eval_cases`、`paired_delta_interval`。

## 公开接口

- `align_eval_cases(baseline, candidate, *, expected_keys=None, key_field="case_id", score_field="score", protocol_fields=("dataset_version", "protocol")) -> dict` — 严格配对 A/B 评测样本并输出覆盖与异常诊断
- `paired_delta_interval(pairs, *, seed=0, resamples=2000, confidence=0.95, min_pairs=5) -> dict` — 固定随机种子的配对 bootstrap 均值差分、置信区间、胜负统计与保守结论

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

[查看 eval_kit 实现](../eval_kit.py)

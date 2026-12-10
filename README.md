# Scaffold Libs

面向 **Scaffold 标准 v1.1** 的顶层领域公共库（只供 `scaffolds/*/run.py` 调用，不直接暴露给 Agent）。

## 模块清单

| 模块 | 领域 | 核心能力 |
|---|---|---|
| `io_kit.py` | 通用基础 | 四类语义异常（`InputInvalid` / `SourceUnavailable` / `ContractViolation` / `BudgetExceeded`）、安全 JSON 读写、Schema 校验、标准 stdout 响应封装 |
| `recon_kit.py` | 侦察（Recon） | HTTP 重试抓取、多格式/中文相对时间转 ISO-8601 UTC、HTML/CDATA 与占位符清洗、指纹去重、关键词匹配、标准线索卡（Lead Card）构造 |
| `draft_kit.py` | 策划（Planner / Draft） | 日期解析、幂等排期键、平台发布节奏与断更缺口分析、滞留选题检测、无冲突空档推荐、七维选题加权评分 |
| `review_kit.py` | 复盘（Reviewer / Review） | 安全统计原语（`safe_div` / `mean` / `median` / `coverage` / `pct_change`）、互动综合分、Top N% 爆款划分、多维 Lift 归因表、画像增量候选提取 |

## 使用方式

在 Scaffold 工作区根目录将本仓库作为 `libs/` 目录挂载（或通过 `pip install -e .` 安装）：

```text
workspace/
├── libs/          # 本仓库
└── scaffolds/     # https://github.com/7skulll/Scaffolds
```

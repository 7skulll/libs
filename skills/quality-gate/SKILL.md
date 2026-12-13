---
name: quality-gate
description: 发布前双关卡质检：先用 libs.guard_kit / content_kit / profile_kit / image_kit / media_kit 做确定性安全与规格硬检，再结合平台合规与产物维度规范给出三级结论和返工指引。
---

# 发布前合规与质量双关卡

在内容公开发布或正式交付前，一次完成「安全合规 + 产物质量 + 人设一致性」把关，避免敏感信息泄露、平台违规或低质量成片流出。

## 输入

- 待检查的交付物（文案文本、HTML、图片路径或视频路径）
- 可选：目标发布平台（`xiaohongshu` / `douyin` / `bilibili` / `wechat_mp` / `generic`）、项目画像与 `.env` 路径

## 标准三步把关流程

### 1. 确定性自动硬检（先跑代码，再做人工审读）

按交付物类型运行对应 `libs.*` 确定性检查：

```python
from libs.guard_kit import load_sensitive_env_literals, scan_public_copy

# 1) 出站公开文案防泄露（BLOCK 级必须清零，WARN 级提示核对）
literals = load_sensitive_env_literals(".env")
leak = scan_public_copy(copy_text, env_literals=literals)
```

按产物类型补充对应检查：
- **富文本 / 公众号 HTML**：调用 `libs.content_kit.lint_rich_html(html, profile="wechat_mp")` 检查禁用标签/CSS 与 `<span leaf="">` 包裹；
- **文字质量**：调用 `libs.content_kit.score_ai_style(copy_text)` 与 `check_text_length(...)` 检查 AI 味与字数边界；
- **卡片 / 海报图片**：调用 `libs.image_kit.audit_card_density(image_path)` 拦截死空白与排版空洞；
- **视频成片**：调用 `libs.media_kit.verify_video_output(video_path)` 与 `measure_loudness(video_path)` 校验编码规格与响度；
- **有账号画像时**：调用 `libs.profile_kit.evaluate_persona_consistency(dimension_scores, redline_triggered=...)` 计算人设一致性分（默认非阻断提醒，严重偏离赛道或触发红线会强制封顶提示）。

### 2. 平台合规与红线审读

1. 加载通用合规规则：`references/general-rules.md`（绝对化用语、医疗/金融功效宣称、版权与虚假宣传）。
2. 按目标平台加载对应细则：
   - 小红书 → `references/platform-xiaohongshu.md`
   - 抖音 → `references/platform-douyin.md`
   - B站 → `references/platform-bilibili.md`
   - 通用平台 → 仅使用通用规则
3. 若项目启用了 `libs.profile_kit`，通过 `render_profile_text(profiles_dir, name, layer="publish")` 加载 `platforms.md` 与 `preferences.md` 红线核对。

### 3. 质量分级与返工指引

按 `references/review-dimensions.md` 与 `references/review-levels.md` 综合判定：
- **不达标（block / rework）**：命中 `scan_public_copy` 的 `BLOCK` 项、合规高风险、富文本 `lint_rich_html` 有 `errors`、或成片/卡片硬规格失败 → 按 `references/rework-rules.md` 给出具体返工步骤。
- **需修改（warn）**：无硬拦截，但存在 `WARN` 提示、人设轻微偏离或轻微可读性瑕疵 → 列出 Top 3 修改建议。
- **可发布（pass）**：硬检全部通过且合规/质量达标。

## 输出格式

输出结构化结论，包含：`overall_verdict`（`pass` / `warn` / `fail`）、`platform`、`deterministic_checks`（各 `libs.*` 实测结果）、`compliance_issues`、`quality_dimensions` 与 `top_fixes`（最多 3 条最高优先级修改建议）。

## 参考规范

- `references/general-rules.md` — 通用内容合规与广告法规则
- `references/platform-xiaohongshu.md` — 小红书平台规则
- `references/platform-douyin.md` — 抖音平台规则
- `references/platform-bilibili.md` — B站平台规则
- `references/review-dimensions.md` — 文本/图片/视频产物审核维度
- `references/review-levels.md` — 三级判定标准
- `references/rework-rules.md` — 不达标返工指引

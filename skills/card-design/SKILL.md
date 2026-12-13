---
name: card-design
description: 社媒卡片与海报视觉设计系统：提供命名风格库、配色、中文字体层级、满画幅布局骨架与基于 libs.image_kit.audit_card_density 的死空白确定性质检，避免模板化 PPT 与廉价 AI 感。
---

# 卡片视觉设计系统

本 Skill 是卡片/海报生成前的**视觉设计规范 + 确定性质检闭环**，适用于所有“HTML/CSS → 截图”或程序化卡片渲染任务。核心原则：**高级感来自克制、层级、网格与填满，而非阴影、圆角与蓝紫渐变堆砌**。

## 标准五步流程

1. **先锁定命名风格**：阅读 `references/styles.md`（9 种命名风格：瑞士极简、杂志编辑、新中式墨韵、奶油温柔、多巴胺 Y2K、高奢黑金、手账贴纸、极客终端、植物清新）。
   - 用户已指定风格 → 直接沿用。
   - 用户未指定 → 按内容品类和平台给出 3–4 个候选风格供确认；若用户要求直接出图，默认选用最契合的一种并显式说明，方便随时切换。
2. **锁定配色与版式性格**：严格执行所选风格的字体、配色 Hex 与装饰边界，整套卡片全程不换色、不混搭（配色补充见 `references/palettes.md`）。
3. **设定字体层级**：按 `references/typography.md` 执行「字越大越细」（大标题用 Thin/Light，小字才用粗体），手机端正文不小于 28px，正文不使用纯黑。
4. **套用卡型骨架并规划几何**：
   - 从 `references/card-recipes.md` 选择封面/账本/管线/对比/矩阵/数据/金句骨架，按其最小密度线填充内容。
   - 需要多图拼图、裁切适配或去水印边距时，用 `libs.image_kit.plan_image_fit()`、`plan_grid_layout()` 与 `plan_margin_crop()` 计算精确像素框。
   - 需要按给定字体校验卡片文案是否溢出时，用 `libs.image_kit.fit_text_in_box()` 测量墨迹范围。
5. **渲染后硬门禁质检**：
   - 对每张成图调用 `libs.image_kit.audit_card_density(image_path)`：
     ```python
     from libs.image_kit import audit_card_density

     audit = audit_card_density("out/card_01.png", min_span=0.80, max_dead_band=0.15)
     assert audit["passed"], audit["problems"]
     ```
   - 若命中 `bottom_dead_band`、`middle_dead_gap`、`low_vertical_span` 或 `top_heavy_layout`，按 `references/layout-laws.md` 的「欠填修正阶梯」补内容、换省高骨架或调整画幅后重渲，全部通过再交付。
   - 需要控制发布体积时，调用 `libs.image_kit.encode_image_to_limit()` 压到目标字节上限以内。

## 铁律速查

- **填满画幅**：内容纵向跨度达标，任何无理由空白带超过 15% 画高判失败；严禁用 `flex: 1` 硬顶垂直居中或塞无意义装饰图形填空（见 `references/layout-laws.md`）。
- **去 AI 廉价感**：禁用蓝紫科技渐变、渐变文字（`bg-clip-text`）、玻璃拟态、emoji 当功能图标以及“居中一切”（见 `references/anti-ai-slop.md`）。
- **可选画像联动**：若项目启用了 `libs.profile_kit`，通过 `render_profile_text(profiles_dir, name, layer="produce")` 读取 `style.md` 配色/调性偏好，但不得违背本系统的清晰度与满画幅底线。

## 参考规范

- `references/styles.md` — 9 种命名风格规格库（字体、Hex、版式性格、适用场景）
- `references/palettes.md` — 细分配色板与对比度建议
- `references/typography.md` — 中文字体层级、字重对比与最小字号死线
- `references/layout-laws.md` — 满画幅法则、4 带密度与欠填/溢出修正阶梯
- `references/anti-ai-slop.md` — AI 廉价感反例清单与高杠杆改进动作
- `references/card-recipes.md` — 各卡型骨架与最小信息密度线

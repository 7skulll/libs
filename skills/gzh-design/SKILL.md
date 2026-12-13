---
name: gzh-design
description: 微信公众号文章内联 HTML 排版系统：依托多套主题组件库与通用增量库，将 Markdown/Docx/PDF/纯文本装配为粘贴后样式不丢失的纯 section 正文片段，并用 libs.content_kit.lint_rich_html 与 libs.document_kit 做确定性解析与合规把关。
---

# 微信公众号文章排版流程

将文章转换为可直接粘贴进微信公众号编辑器、且样式不丢失的纯 `<section>…</section>` 内联 HTML 片段。核心原则：**具体 HTML 一律从 `references/` 主题组件库与通用增量库取用，不凭记忆手写**。

## 执行流程

### 1. 输入归一化
- 输入为 Markdown 时直接进入第 2 步。
- 输入为 `.docx`、`.pdf`、`.xlsx` 或纯文本时，优先用 `libs.document_kit.parse_document(path)` 提取带标题层级与页码的结构化文本块，再按 `references/format-normalize.md` 归一化为 Markdown 草稿并确认结构（用户要求「一键/自动排」时直接执行并在交付时说明推断依据）。

### 2. 选择主题并读取两份组件库
1. 读取 `references/theme-index.md`，按文章题材推荐最契合的主题（如教程/盘点 → 摸鱼绿、深度观点 → 红白色系、科技评论 → 石墨极简、随笔 → 留白禅意、对比评测 → 摸鱼票据、案例复盘 → 橄榄手记），经用户确认或按全自动模式选定。
2. 同时读取：
   - 对应主题组件库 `references/theme-<标识>.md`；
   - 通用增量库 `references/common-components.md`（代码块、图片/GIF、小标签标题，按当前主题主色换色）。

### 3. 判定文章类型并按配方装配 HTML
- 解析标题、开头引言、章节 `##`、子章节 `###`、加粗/高亮/下划线、引用、代码块、图片/GIF 与表格，判定主导文章类型（教程、盘点、观点、访谈、数据复盘、随笔或案例实战）。
- 严格遵循所选主题的「文章类型 → 组件组合配方」与「完整文章模板骨架」装配，**单篇文章不跨主题混用组件**。
- 必须落实的排版细节：
  - 章节自动编号（`01 / 02 / 03…`）；
  - 每段正文主动提炼 1–3 处 4–15 字核心短语加主题下划线标记；
  - 所有中文正文节点使用 `<span leaf="">` 包裹，标点统一使用中文全角（代码块与英文专名除外）；
  - 仅输出纯 `<section>…</section>` 正文片段，不包含 `<!DOCTYPE>`、`<html>`、`<head>`、`<body>`；
  - 尾部作者签名未提供署名时保留 `{{作者名}}` 占位，不写死固定人名。

### 4. 确定性合规硬检（强制清零 ERROR）
用 `libs.core.write_text()` 落盘后，必须运行 `libs.content_kit.lint_rich_html()`：
```python
from libs.content_kit import lint_rich_html

report = lint_rich_html(html_text, profile="wechat_mp", check_cjk_punctuation=True)
assert report["ok"], report["errors"]
```
- 若 `report["errors"]` 非空（禁用 `<style>` / `<div>` / `class` / `id` / `position` / `float` / `display:grid` / `var(--*)` / 缺少 `<span leaf="">`），必须回到第 3 步修正后重检；
- `cjk_half_punctuation` 警告同样建议清零后再交付。

## 参考规范

- `references/theme-index.md` — 全部主题清单与适用场景索引
- `references/common-components.md` — 通用代码块、图片/GIF 与小标签组件
- `references/format-normalize.md` — 非 Markdown 输入归一化规则
- `references/custom-theme-spec.md` — 自定义新主题生成与登记规范
- `references/theme-*.md` — 各套独立主题组件库与完整骨架

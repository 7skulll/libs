# 内容制作领域说明

公开入口位于 `libs.content_kit`。计数、限长检查、AI 味启发式评分与富文本 HTML 合规检查均使用 Python 标准库，纯计算，无 I/O。

## 中英混排计数

- `count_text(text) -> TextCounts` 返回 `cjk_chars`、`en_words`、`num_groups`、`punct`、`total_chars`、`no_space_chars` 和 `social_count`。空字符串的所有计数为零。
- CJK 字符逐码点计数，覆盖汉字及常见日文和韩文字符。英文单词按 ASCII 字母统计，允许词内连字符和直、弯撇号。由点或逗号连接的 ASCII 数字段算一组。其余非空白码点进入 `punct`，包括非 ASCII 字母、emoji 和组合符。
- `social_count` 是上述四种互斥单元的和。Unicode 组合序列按各自码点计算，平台若按字素或 UTF-16 单元计费，需要提供相应口径。`total_chars` 是 Python 码点数，`no_space_chars` 排除 Unicode 空白。

## 长度检查

- `check_text_length(text, *, minimum=0, maximum, metric="social_count") -> TextLengthCheck` 判断所选计数是否处于闭区间。返回 `actual`、`minimum`、`maximum`、`status`（`under`、`ok`、`over`）与非负 `difference`。达标时差值为零。
- 目标区间和使用口径由调用方提供。无效文本、未知指标或无效区间抛 `InputInvalidError`。

## AI 味启发式检测

- `score_ai_style(text, *, mode="long", threshold=45.0, weights=None) -> dict` 对 Markdown 或纯文本做五维启发式评分（0~100，越高越像 AI 生成），默认 `total_score < threshold` 判通过（`passed=True`）。
- 维度包括句长突发性（`burstiness`）、AI 套话（`phrases`，按 span 去重防重叠重复计数）、AI 高频词密度（`vocab`）、教科书枚举结构（`structural`）和标点单调度（`punctuation`）。
- `mode="long"` 使用长文五维权重（`AI_STYLE_WEIGHTS_LONG`）；`mode="short"` 适用于贴图短文（`AI_STYLE_WEIGHTS_SHORT`，跳过句长方差与枚举结构）。该指标用于发布前快速自检，不替代外部专用检测器。

## 富文本 HTML 合规检查

- `lint_rich_html(html, *, profile="wechat_mp", require_leaf_span=None, check_cjk_punctuation=True) -> dict` 检查富文本 HTML 是否触发平台过滤或样式丢失规则。
- `profile="wechat_mp"` 检查 `<style>` / `<script>` / `<div>` / `<link>` / `class` / `id` / `position:fixed|absolute|sticky` / `float` / `@media` / `@keyframes` / `display:grid` / `var(--*)` / 外部字体，并默认核查中文正文是否使用 `<span leaf="">` 包裹与是否存在非代码块半角标点。
- `profile="inline_email"` 适用于通用内联样式邮件，不禁用 `<div>` 且默认不强制 `<span leaf="">`。
- 返回 `ok`（无 `errors` 即为 `True`）、`errors`、`warnings`（每条含 `rule`、`message`、`count`）以及包裹与标点计数。

```python
from libs.content_kit import check_text_length, count_text, lint_rich_html, score_ai_style

draft = "你好 OpenAI 2026!"
assert count_text(draft)["social_count"] == 5
assert check_text_length(draft, maximum=4)["difference"] == 1

ai_report = score_ai_style(
    "随着技术的发展，综上所述，我们要赋能生态闭环，打造核心竞争力，提升效率。",
    mode="short",
)
assert ai_report["passed"] is False
assert ai_report["hit_phrases"]

html_report = lint_rich_html('<section style="color:#333"><span leaf="">测试正文。</span></section>')
assert html_report["ok"] is True
```

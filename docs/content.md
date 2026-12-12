# 内容制作领域说明

公开入口位于 `libs.content_kit`。计数和限长检查使用 Python 标准库，纯计算，无 I/O。

## 中英混排计数

- `count_text(text) -> TextCounts` 返回 `cjk_chars`、`en_words`、`num_groups`、`punct`、`total_chars`、`no_space_chars` 和 `social_count`。空字符串的所有计数为零。
- CJK 字符逐码点计数，覆盖汉字及常见日文和韩文字符。英文单词按 ASCII 字母统计，允许词内连字符和直、弯撇号。由点或逗号连接的 ASCII 数字段算一组。其余非空白码点进入 `punct`，包括非 ASCII 字母、emoji 和组合符。
- `social_count` 是上述四种互斥单元的和。Unicode 组合序列按各自码点计算，平台若按字素或 UTF-16 单元计费，需要提供相应口径。`total_chars` 是 Python 码点数，`no_space_chars` 排除 Unicode 空白。

## 长度检查

- `check_text_length(text, *, minimum=0, maximum, metric="social_count") -> TextLengthCheck` 判断所选计数是否处于闭区间。返回 `actual`、`minimum`、`maximum`、`status`（`under`、`ok`、`over`）与非负 `difference`。达标时差值为零。
- 目标区间和使用口径由调用方提供。无效文本、未知指标或无效区间抛 `InputInvalidError`。

```python
from libs.content_kit import check_text_length, count_text

draft = "你好 OpenAI 2026!"
assert count_text(draft)["social_count"] == 5
assert check_text_length(draft, maximum=4)["difference"] == 1
```

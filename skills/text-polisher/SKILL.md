---
name: text-polisher
description: 七轮系统化文案润色与中英文去 AI 感改写，结合 libs.content_kit.score_ai_style 与长度检查做确定性双门禁把关，适用于润色改稿、去 AI 味、校对与旧稿翻新。
---

# 文本润色与去 AI 感工作流

通过「七轮聚焦扫描 + 去 AI 感改写 + 确定性 `libs.content_kit` 双门禁」打磨文案，让文字清晰、具体、有节奏且像真人写作。

## 输入与可选参数

- 待编辑原文（Markdown 或纯文本）
- 可选：文案目标（品牌认知 / 转化 / 留存）、平台字数上限、侧重点（全面打磨 / 仅去 AI 感 / 仅语法精简）、以及项目画像（如使用 `libs.profile_kit` 可读取 `style.md` 对齐个人习惯）

## 执行流程

### 1. 基线测量（先量化，再改稿）
在动手改写前，先用 `libs.content_kit` 测出原文的字数与 AI 味基线：
```python
from libs.content_kit import check_text_length, count_text, score_ai_style

counts = count_text(draft)
baseline = score_ai_style(draft, mode="long")  # 短图文使用 mode="short"
```
记录 `total_score`、`hit_phrases`、`hit_vocab` 与句长变异系数（`dimensions["burstiness"]`），作为改稿重点清单。

### 2. 七轮聚焦扫描
每轮只聚焦一个维度，避免顾此失彼：
1. **清晰度**：核心观点能否在 5 秒内抓住？删掉绕弯表述。
2. **语气**：是否匹配目标受众与创作者个人风格？
3. **价值感**：每段是否都有具体信息增量？
4. **证据**：论点是否有数据、事实或案例支撑？不编造数据。
5. **具体性**：把抽象宣称改为可验证事实（如“节省时间” → “每周从 4 小时缩到 15 分钟”）。
6. **情感与连接**：用具体场景与读者建立共鸣，不喊空口号。
7. **风险**：排查绝对化用语、歧义与不当承诺。

### 3. 去 AI 感改写
按语言加载对应参考规范：
- 通用填充短语与回避结构：`references/phrases-to-remove.md`、`references/structures-to-avoid.md`、`references/plain-english-alternatives.md`
- 中文专项去 AI 味：`references/zh-ai-markers.md`（中文禁用词、标点、句式与活人感，含社媒短文特化）
- 旧稿翻新与自查清单：`references/content-refresh.md`、`references/checklist.md`

核心改写纪律：
- 删掉「综上所述 / 值得一提的是 / 在当今背景下 / 赋能 / 生态闭环」等套话与高频 AI 词；
- 打破「第一、第二、第三」「不是 X，而是 Y」等公式化结构；
- 用主动语态和具体动词替代「进行/开展/实施 + 名词」；
- 拉开句长节奏（长短句交替），自然使用问号、括号或破折号，避免全文只有等长陈述句。

### 4. 确定性门禁复核（不过关继续改）
改稿完成后必须重新调用 `libs.content_kit` 校验：
```python
after = score_ai_style(revised, mode="long", threshold=45.0)
assert after["passed"], (after["total_score"], after["hit_phrases"], after["hit_vocab"])
# 若调用方指定了字数范围：
length_check = check_text_length(revised, minimum=min_len, maximum=max_len)
```
- **前置门**：`score_ai_style()` 通过（`passed=True`，且相对基线明显下降）；
- **综合门**：按清晰度、节奏感、真实感、价值密度、语气匹配五维复核（满分 50，目标 ≥ 35）。

## 交付格式

输出：
1. 修改后的完整文案；
2. 改前 / 改后 `score_ai_style` 分数与命中套话/词汇清零情况（以及字数校验结果）；
3. 3–6 条关键修改说明。

## 参考规范

- `references/zh-ai-markers.md` — 中文去 AI 感规则与禁用词表
- `references/phrases-to-remove.md` — 填充短语清除清单
- `references/structures-to-avoid.md` — 公式化结构回避清单
- `references/plain-english-alternatives.md` — 英文简洁替代词表
- `references/checklist.md` — 终稿编辑检查清单
- `references/content-refresh.md` — 旧稿翻新策略

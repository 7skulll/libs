---
name: voice-builder
description: 通过两批结构化访谈与 3-5 篇写作样本实证分析，构建创作者个人定位（about-me.md）与声音画像（voice.md），并可按需通过 libs.profile_kit 原子同步到六维账号画像。
---

# 创作者声音画像构建

通过「6 题结构化访谈 + 3–5 篇写作样本跨篇实证分析」，提炼创作者的正向写作信号（怎么写）与缺失信号（从不怎么写），确保后续内容风格高度一致。

## 输入

- 参与 6 题简短访谈（身份定位、目标受众、主题支柱、行业观点、人设承诺、内容禁区）
- 3–5 篇创作者本人的真实写作样本（若暂无样本，可输入 `use samples` 使用 `references/sample-content.md` 演练）
- 可选：若项目已启用 `libs.profile_kit`，可传入 `profiles_dir` 与画像名，预读已有定位并把分析结果同步回 `style.md` / `identity.md`

## 执行步骤

1. **直接进入访谈**：不做冗长开场白，按 `references/interview-questions.md` 分两批提问（第 1 批 4 题：定位、受众、主题支柱、观点；第 2 批 2 题：人设承诺、禁区）。若已有 `libs.profile_kit` 画像，先用 `read_profile_files()` 预填已知项，跳过重复问题。
2. **生成 `about-me.md`（≤ 300 词）**：结构包含「身份与定位 / 目标受众 / 内容主题支柱 / 行业观点 / 人设承诺 / 内容禁区」，确保每行都是后续创作可直接引用的具体信息。
3. **收集 3–5 篇写作样本**：少于 3 篇不进入样本分析（除非用户明确选择 `use samples`）。
4. **跨样本实证分析**：按 `references/voice-analysis-dimensions.md` 从四个维度跨篇提取规律（不以单篇特例下结论，风格矛盾时如实记录不强行平滑）：
   - **声音信号**：句长、段落节奏、人称、语调、标志性表达、CTA 习惯；
   - **结构信号**：篇幅区间、列表与散文比例、开头/结尾模式、过渡方式；
   - **主题信号**：高频主题、隐含受众与立场；
   - **缺失信号**：样本中从未出现的词汇、标点、开头套路与语调。
5. **生成 `voice.md`（≤ 500 词）**：合并正向信号与缺失信号，结构包含「我听起来像谁 / 语气基调 / 句子节奏 / 开头钩子 / 我怎么开头 / 我怎么收尾 / 标志性表达 / 内容禁区 / 这个声音从不做的事」。所有条目必须有样本实证，不得编造，产物中不使用 em dash。
6. **原子落盘与可选画像同步**：
   - 独立产物使用 `libs.core.write_text()` 原子写入 `about-me.md` 与 `voice.md`；
   - 若用户希望纳入六维画像体系，调用 `libs.profile_kit.write_profile_file()` 将定位要点同步到 `identity.md`、将声音规则同步到 `style.md`、将禁区同步到 `preferences.md`。

## 参考规范

- `references/interview-questions.md` — 两批 6 题访谈清单与选项
- `references/voice-analysis-dimensions.md` — 四维样本分析标准与实证判定方法
- `references/sample-content.md` — 无样本时的演示样本集

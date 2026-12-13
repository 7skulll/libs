# Agent Skills 库

以下 Agent Skills 可以独立调用，也可以按需串联使用。各 Skill 已解耦宿主路径，直接对接 `libs.*` 确定性能力库形成闭环。

## 工程研发与视频制作

| Skill | 适合什么时候用 | 交付结果 |
|---|---|---|
| [`grill-me`](grill-me/SKILL.md) | 开发目标、业务行为或范围需要确认 | 已确认的目标、范围、验收条件和待定事项 |
| [`software-implement`](software-implement/SKILL.md) | 实现功能、修复缺陷或重构 | 代码改动、检查结果和验证缺口 |
| [`software-audit`](software-audit/SKILL.md) | 独立复核 PR、diff、提交或模块 | 有证据的审计发现、审查范围和验证缺口 |
| [`video-produce`](video-produce/SKILL.md) | 用 `libs.motion_kit` / `media_kit` 制作高质量视频并完成双闭环验收 | 达标成片、Contact Sheet 视觉审片结论与实测规格 |

## 内容创作、视觉与质量把关

| Skill | 适合什么时候用 | 对接能力库与交付结果 |
|---|---|---|
| [`card-design`](card-design/SKILL.md) | 制作社媒卡片/海报，避免模板化 PPT 与底部死空白 | 9 套命名视觉风格 + `libs.image_kit.audit_card_density()` 硬门禁质检 |
| [`text-polisher`](text-polisher/SKILL.md) | 文案七轮打磨、去 AI 味改写与旧稿翻新 | 中英文去 AI 感清单 + `libs.content_kit.score_ai_style()` / `check_text_length()` 双门禁 |
| [`gzh-design`](gzh-design/SKILL.md) | 将 Markdown/Docx/PDF 排版为可直接粘贴的公众号内联 HTML | 多套主题组件库 + `libs.document_kit` 归一化 + `libs.content_kit.lint_rich_html()` 合规校验 |
| [`quality-gate`](quality-gate/SKILL.md) | 发布前做安全防泄露、平台合规、产物规格与人设一致性把关 | `libs.guard_kit.scan_public_copy()` + `libs.profile_kit.evaluate_persona_consistency()` + 分平台合规规范 |
| [`voice-builder`](voice-builder/SKILL.md) | 通过访谈与写作样本实证分析提炼创作者个人声音画像 | `about-me.md` + `voice.md`，可同步写入 `libs.profile_kit` 六维画像 |
| [`record-card`](record-card/SKILL.md) | 一次一问渐进式访谈，把当天真实做成的事沉淀为版本化经验卡片 | 原子写入的四段演进卡片（用户原话底稿 + 显式标注的 AI 补充） |

默认按需单用：需求明确时直接调用对应 Skill，无需强行串联多个阶段；仅在存在实质需求歧义时先用 `grill-me`，或在发布/合并高风险改动前调用 `quality-gate` / `software-audit`。

每个子目录是一个可单独引入的 Agent Skill。让客户端从它配置的 skills 目录读取整个子目录。

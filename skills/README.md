# Agent Skills 库

以下 Agent Skills 可以独立调用，也可以按需串联使用。

| Skill | 适合什么时候用 | 交付结果 |
|---|---|---|
| [`grill-me`](grill-me/SKILL.md) | 开发目标、业务行为或范围需要确认 | 已确认的目标、范围、验收条件和待定事项 |
| [`software-implement`](software-implement/SKILL.md) | 实现功能、修复缺陷或重构 | 代码改动、检查结果和验证缺口 |
| [`software-audit`](software-audit/SKILL.md) | 独立复核 PR、diff、提交或模块 | 有证据的审计发现、审查范围和验证缺口 |
| [`video-produce`](video-produce/SKILL.md) | 用 `libs.motion_kit` / `media_kit` 制作高质量视频并完成双闭环验收 | 达标成片、Contact Sheet 视觉审片结论与实测规格 |

默认按需单用：需求明确时直接调用 `software-implement` 或 `video-produce`，无需强行串联多个阶段；仅在存在实质需求歧义时先用 `grill-me`，或在需要独立把关高风险改动时再调用 `software-audit`。

每个子目录是一个可单独引入的 Agent Skill。让客户端从它配置的 skills 目录读取整个子目录。Codex 中可以用 `$grill-me`、`$software-implement`、`$software-audit` 或 `$video-produce` 显式调用已发现的 skill。

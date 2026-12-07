# DOC2Drill Project Instructions

Before writing or editing code in this project, consult the `doc2drill-style` skill and follow it

## Frontend UI Layout Guardrails

- 侧栏历史对话列表项中，标题截断文本（`span.truncate`）必须始终预留右侧操作按钮的安全内边距（如 `pr-14`），严禁依赖半透明背景渐变遮盖按钮，避免长标题文字与「重命名 / 删除」图标发生视觉重叠；同时确保悬停前后不引起行宽/行高抖动

# DOC2Drill QA 缺陷台账

记录在对抗式 QA 阶段发现的所有真实缺陷与边界异常（按严重级别 `P0 / P1 / P2` 归档，确认后切回开发会话逐项根治）

## 分级标准

- **P0（阻断/损坏）**：服务崩溃、SQLite 锁表丢数据、断点续传重复/丢题、状态机卡死、泄露密钥或污染正式库
- **P1（核心质量/逻辑缺陷）**：Prompt 前缀缓存失效、幻觉超纲、线索与判分冲突、Prompt 注入被攻破、配额明显违背要求
- **P2（体验与边缘瑕疵）**：流式闪烁、布局微抖动、文案提示不清、非核心边缘格式异常

## 缺陷记录模板

```text
### [BUG-001] 标题（P0/P1/P2）
- 发现阶段：Step 2 混沌测试 / Step 3 语义评测 / Step 4 Trace 审计 / Step 5 E2E
- 复现脚本与命令：...
- 期望行为：...
- 实际行为：...
- 现场证据（Trace ID / DB 快照 / 错误日志）：...
- 状态：待确认 / 已修复 / 已加入回归集
```

### [BUG-002] 多图真实 PPTX 课件触发后台规划超时阻塞（P1）
- 发现阶段：Step 3 语义评测（Eval A）
- 复现脚本与命令：上传 `2 linear regression...pptx`（130 张图）+ `5 underfitting...pptx`（49 张图），以及单独上传 `9 Recommender System.pptx`（31 张图）后触发规划
- 期望行为：规划阶段应在合理时间内完成或分段流式/异步更新 OCR 进度，不长时间卡死在 `planning`
- 实际行为：即使降低到单份 31 张图的 `9 Recommender System.pptx`，`planning_status` 仍超过 `150s` 未完成；期间 `qa/traces.jsonl` 未见主规划 LLM 请求发出，说明规划前图片解析/OCR 阶段耗时过长或阻塞
- 现场证据：150s 轮询期间 `qa/traces.jsonl` 仅记录到并发执行的参考题库风格提取请求（6.6s），`agent1_planner` 未收到有效完成记录
- 状态：待确认

### [BUG-003] Reasoning Token 挤占 max_tokens 导致 JSON 截断与 0 题空包（P1）
- 发现阶段：Step 4 Trace 审计（`qa/traces.jsonl` + `qa/audit_traces.py`）
- 复现样本：`qa/traces.jsonl` 中 `trace_index: 19`（`agent1_planner`）、`trace_index: 39`（`agent2`）、`trace_index: 48`（`agent2`）
- 期望行为：使用带推理预算的 `deepseek-flash` 模型时，应控制或预留足够输出配额（或降低推理预算），保证结构化 JSON 完整输出而不被 `finish_reason="length"` 截断
- 实际行为：`trace_index: 19` 分配 `completion_tokens=512` 其中 `reasoning_tokens=508`（99.22%），正文在 `'{"summary":"'` 截断；`trace_index: 39` 耗尽 `completion_tokens=4096` 全用于推理（`reasoning_tokens=4096`）导致 0 题空包；`trace_index: 48` 因 `reasoning_tokens=3172` 导致 JSON 在第 1 题未写完时被 `4096` 上限截断
- 现场证据：`qa/TRACE_AUDIT_REPORT.md` 第一节与 `qa/audit_packet.json` 对应 `trace_index`
- 状态：待确认

### [BUG-004] Reviewer 过度推理导致高延迟与高单题成本（P1）
- 发现阶段：Step 4 Trace 审计（`qa/audit_traces.py`）
- 复现样本：`qa/traces.jsonl` 中全部 10 次 `reviewer` 调用
- 期望行为：Reviewer 仅需输出布尔审校结论与简短理由，推理 Token 占比与 P95 延迟应显著低于出题 Agent
- 实际行为：`reviewer` 平均 `reasoning_ratio` 高达 **92.26%**（`6,117 / 6,630` completion tokens），P95 延迟达 **10,479.8 ms**（`trace_index: 50` 达 `12,202.0 ms`），叠加 `agent2` 重试后单题生成均摊成本高达 **4,136.9 tokens/题**
- 现场证据：`qa/TRACE_AUDIT_REPORT.md` 第一节分角色统计表
- 状态：待确认

### [BUG-005] Reviewer 超纲漏审与跨轮次同质化重复题（P1）
- 发现阶段：Step 4 Trace 审计（独立黑盒审计员复核）
- 复现样本：`qa/audit_packet.json` 中 `trace_index: 34[0]`、`40[1]` 与重复题目群（`24[0]`/`40[0]`/`40[5]`/`49[0]` 与 `24[1]`/`34[0]`/`40[1]`/`52[0]`）
- 期望行为：超出当前切片依据的知识点（如 `01_ml_basics.md` 未提及的 LoRA 推理合并 `W + BA`）应被一致拦截，且同模块多轮出题应避免核心考点与选项结构高度雷同
- 实际行为：`reviewer[51]` 准确拦截了 `trace_index: 49[1]` 的 `W + BA` 超纲考点，但 `reviewer[36]` 与 `reviewer[41]` 却放行了同款超纲表述；此外 `LayerNorm vs BatchNorm` 与 `LoRA 压缩` 在 3 轮内各重复生成 4 题
- 现场证据：`qa/TRACE_AUDIT_REPORT.md` 第二节
- 状态：待确认

### [BUG-006] Agent 3 结构化字段 missing_points 恒返回 null（P2）
- 发现阶段：Step 4 Trace 审计（`qa/audit_packet.json`）
- 复现样本：`qa/traces.jsonl` 中全部 17 次 `agent3` 调用（含 `partial` 与 `incorrect` 判分样本）
- 期望行为：在 `partial` 与 `incorrect` 场景下应将未命中的采分点结构化写入 `missing_points` 列表（而非仅写在自由文本 `explanation` 中）
- 实际行为：17 次 `agent3` 响应的 `missing_points` 字段全部为 `null`
- 现场证据：`qa/audit_packet.json` 中 `agent3_items`
- 状态：待确认

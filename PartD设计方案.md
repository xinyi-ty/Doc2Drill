# DOC2Drill Part D（反馈闭环与真 Agent 演进）详细设计方案

## 一、配置增量（`config.yaml`）

```yaml
quiz_generation:
  min_questions: 1
  max_questions: 200
  batch_size: 8
  max_concurrent_batches: 3
  batch_max_retries: 2
  batch_retry_base_delay_sec: 2.0
  dedup_similarity_threshold: 0.78
  max_gap_fill_rounds: 2
  enable_reviewer: true
  max_review_revisions: 2

grading_worker:
  poll_interval_sec: 1.0
  worker_concurrency: 3
  max_auto_retries: 3
  retry_base_delay_sec: 2.0
  enable_tool_lookup: true
  max_tool_rounds: 2
```

---

## 二、SQLite 数据库增量设计

在 Part A~C 现有表结构基础上新增 1 张日志表，并对 `question_attempts` 与 `quiz_sets` 做兼容扩展：

1. **`quiz_review_logs`**（Generator–Critic 质检与打回全链路日志）
   * `id` (TEXT PK, UUID)
   * `quiz_set_id` (TEXT FK → `quiz_sets.id` ON DELETE CASCADE)
   * `batch_id` (TEXT)
   * `module_title` (TEXT)
   * `revision_round` (INTEGER, 0=初审, 1..N=打回重写轮次)
   * `question_stem` (TEXT)
   * `passed` (INTEGER, 1=通过, 0=驳回)
   * `rejection_reason` (TEXT, 可空)
   * `action_taken` (TEXT: `accepted` / `rewritten` / `discarded`)
   * `created_at` (TEXT)

2. **`question_attempts` 表扩展**
   * 新增 `source_citations` (TEXT, JSON 数组，记录 Agent 3 触发工具检索后引用的原文出处，格式如 `[{"filename": "...", "heading_path": "...", "excerpt": "..."}]`)
   * 新增 `used_tool_lookup` (INTEGER, 默认 0，标记本次判分是否自主触发过原文检索工具)

3. **`quiz_sets` 表扩展**
   * 新增 `review_rejected_count` (INTEGER, 默认 0，累计被质检打回的题目数)
   * 新增 `review_discarded_count` (INTEGER, 默认 0，超过重写上限被丢弃的题目数)

---

## 三、核心闭环模块设计

### 3.1 出题质检与自动打回闭环（`doc2drill/agents/reviewer.py`）

* **审查维度**：每个批次在 Agent 2 生成题目后、文本查重与入库前，由 `review_batch_questions()` 批量审查以下三项：
  1. **不超纲检查**：题干与考察知识点是否严格源自当前模块参考资料原文
  2. **自洽无歧义检查**：题干条件、选项互斥性、标准答案与 `answer_hint` / `rubric_points` 是否逻辑一致
  3. **实质撞题检查**：是否与参考题库（`reference_profiles.sample_stems`）语义实质撞题
* **打回与重写闭环（`api/quiz_service.py`）**：
  * 未通过质检的题目携带具体 `rejection_reason` 与原题草稿，调用 Agent 2 的 `rewrite_rejected_questions()` 进行定向重写，重写后再送 Reviewer 复审
  * 最多执行 `max_review_revisions`（默认 2 次）打回重写；超过上限仍不合格的题目予以丢弃（`action_taken = 'discarded'`），并将产生的题量缺口计入 `gap_counts` 触发补缺批次
  * 每一轮审查与重写结果均写入 `quiz_review_logs`，完整可追踪“初审驳回 → 重写 → 通过/丢弃”链路

### 3.2 批改期按需自主回查原文（`llm_client.py` + `grader.py`）

* **轻量 Tool Use 封装（`call_llm_structured_with_tools`）**：
  * 为 Agent 3 挂载 OpenAI Function Calling 工具 `search_source_chunks(query: str, top_k: int = 4)`
  * 工具执行器在当前 `conversation_id` 对应的 `document_chunks` 中结合关键词与 `retrieve_top_chunks()` 召回最相关的原文切片（返回 `filename`、`heading_path`、`content_text`）
* **按需触发策略**：
  * 常规作答仍直接依赖“题干 + 答案线索 + Rubric”单轮完成，保持低 Token 开销
  * 在 Agent 3 系统提示词中约定：当用户给出了教材中较偏门但可能正确的等价表述、跨章节综合推导，或模型对自身判分置信度较低时，**自主调用 `search_source_chunks` 工具核实原文**（最多 `max_tool_rounds = 2` 轮），确认后再输出最终得分、解析与 `source_citations` 原文出处引用

### 3.3 错题画像驱动自适应补题（`doc2drill/weakness.py` + `planner.py`）

* **薄弱点画像聚合（`build_weakness_profile(conversation_id)`）**：
  * 从 `questions` 与 `question_attempts` 实时聚合当前对话各知识模块与题型的作答情况：计算各模块 `accuracy`、`avg_score`、错题数与高频 `missed_points`
  * 计算各模块的建议权重（`recommended_weight`）：未作答或低正确率（如 `< 60%`）模块权重显著上调，高正确率（如 `≥ 85%` 且已答 ≥ 3 题）模块降频并建议提升变式难度
* **自适应定向出题**：
  * 在 Agent 1 `route_chat_message` 上下文中注入当前对话的薄弱点画像摘要
  * 当用户在对话中发起新一轮出题（如“针对我的薄弱点再出一套巩固题”或普通出题指令）时，Agent 1 自动依据画像提高薄弱模块配额，并在 `ModuleAllocation.focus` 中填入高频遗漏采分点以生成变式强化题

---

## 四、主流程调用示意图

### 4.1 Generator–Critic 出题质检打回流程

```text
quiz_service.py：出题质检与打回闭环
  │
  └─ _run_one_batch(batch)
       ├─ Agent 2 generate_module_questions(...) 生成本批初稿
       │
       ├─ [循环 revision = 0 .. max_review_revisions]
       │    ├─ Reviewer Agent review_batch_questions(...) 审查超纲/自洽/撞题
       │    ├─ 记录 quiz_review_logs（accepted / rewritten / discarded）
       │    └─ 若存在被驳回题目且未达上限 → Agent 2 rewrite_rejected_questions(...)
       │
       └─ 最终通过题目进入 dedup 查重与落库；丢弃题目计入 gap_counts 触发补缺
```

### 4.2 Agent 3 按需检索原文批改流程

```text
grader.py：按需 Tool Use 批改流程
  │
  └─ grade_attempt(..., conversation_id)
       ├─ 首轮仅携带题干 + 答案线索 + Rubric + 用户作答调用 Agent 3
       │
       ├─ [模型返回 tool_calls: search_source_chunks(query)]
       │    → 检索当前对话 document_chunks 返回 Top-K 原文片段
       │    → 将检索结果回填对话消息继续推理（最多 max_tool_rounds 轮）
       │
       └─ 输出最终 verdict / score / explanation 与 source_citations（标记 used_tool_lookup=1）
```

---

## 五、API 与前端交互增量

### 5.1 新增与扩展接口

* `GET /api/conversations/{conversation_id}/weakness-profile`：返回各知识模块掌握度、高频遗漏要点与推荐权重
* `GET /api/quiz-sets/{quiz_set_id}/review-logs`：返回该题集的质检打回日志链路与统计摘要
* `GET /api/quiz-sets/{quiz_set_id}`：在题目 `attempt` 中补充 `used_tool_lookup` 与 `source_citations` 字段

### 5.2 前端界面增强

* **复盘弹窗（`CostReviewModal`）升级**：
  * 在“错题本与正确率”标签页顶部增加**薄弱点画像卡片**（展示薄弱模块、高频遗漏考点及一键**“针对薄弱点出 15 道强化题”**按钮，自动向对话发送自适应出题指令）
* **右侧做题面板（`DrillPanel`）增强**：
  * 题集标题旁可点击查看**质检摘要角标**（展示打回重写与拦截日志）
  * 批改结果卡片中若 `used_tool_lookup === true`，展示**“Agent 3 已回查原文核实”**徽标并列出具体 `source_citations`（文件名 + 章节路径 + 原文摘录）

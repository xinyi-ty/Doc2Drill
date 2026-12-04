# DOC2Drill Part C（差异化判题、成本治理与复盘导出）详细设计方案

## 一、配置与依赖增量

### 1.1 `config.yaml` 新增配置项

```yaml
grading_worker:
  poll_interval_sec: 1.0
  worker_concurrency: 3
  max_auto_retries: 3
  retry_base_delay_sec: 2.0

export:
  local_dir: exports

pricing:
  default_input_per_1m: 1.0
  default_cached_input_per_1m: 0.1
  default_output_per_1m: 2.0
  models: {}
```

### 1.2 模型分级路由（`.env`）

复用根目录 `.env` 已预留的分角色环境变量，未单独指定时自动回退至 `LLM_DEFAULT_MODEL`：
* `LLM_AGENT1_MODEL`：规划、模块划分与答疑主控模型
* `LLM_AGENT2_MODEL`：批量出题模型（建议使用指令遵循与结构化输出能力较强的模型）
* `LLM_AGENT3_MODEL`：异步批改与解析模型（可使用高性价比轻量模型压低日常判题费用）

---

## 二、SQLite 数据库增量设计

在 Part A/B 现有表结构基础上新增 1 张表，并对 `questions` 与 `question_attempts` 做兼容扩展：

1. **`questions` 表扩展**
   * 新增 `rubric_points` (TEXT, JSON 数组，存储简答题结构化采分点清单，格式如 `[{"point": "...", "weight": 50}]`，其余题型可空)

2. **`question_attempts` 表扩展**
   * 新增 `hit_points` (TEXT, JSON 数组，记录简答题已命中采分点)
   * 新增 `missed_points` (TEXT, JSON 数组，记录简答题遗漏或错误要点)
   * 新增 `grading_source` (TEXT, 默认 `'llm'`，可选 `'local_rule'` 表示本地秒判无 API 开销)

3. **`llm_usage_logs`**（API 调用成本与缓存命中率台账）
   * `id` (TEXT PK, UUID)
   * `conversation_id` (TEXT, 可空，关联所属对话)
   * `quiz_set_id` (TEXT, 可空，关联所属题集)
   * `agent_role` (TEXT: `agent1` / `agent2` / `agent3`)
   * `model` (TEXT)
   * `input_tokens` (INTEGER, 默认 0)
   * `cached_tokens` (INTEGER, 默认 0)
   * `output_tokens` (INTEGER, 默认 0)
   * `estimated_cost` (REAL, 默认 0.0)
   * `latency_ms` (INTEGER, 默认 0)
   * `created_at` (TEXT)

---

## 三、核心能力升级设计

### 3.1 分题型差异化判题策略（`doc2drill/agents/grader.py` + `quiz_sets.py`）

1. **选择题（`single_choice` / `multiple_choice`）本地秒判 + 错题自动异步解析**：
   * 用户点击提交后，`POST /api/quiz-sets/{id}/questions/{qid}/submit` 在本地执行标准化精确比对（去除空格、转大写、多选排序按集合比对），**0 延迟**得出正误结论
   * 若答对：`grading_status = 'graded'`、`verdict = 'correct'`、`score = 100`、`grading_source = 'local_rule'`（0 API 成本；若用户后续想看解析，可手动点击“生成详细解析”按需触发）
   * 若与本地答案不匹配：立即写入 `verdict = 'incorrect'`、`score = 0`、`grading_source = 'local_rule'`（前端立即反馈“回答错误”），并**直接将解析任务入队 `grading_jobs`**（`grading_status = 'queued'`），由后台 Worker 异步调用 Agent 3 自动生成错因解析并更新为 `graded`
2. **填空题（`fill_blank`）规则初筛 + 语义兜底**：
   * 提交时先执行标准化规则匹配（去除首尾与多余空白、忽略英文大小写、全半角符号与常见中文标点归一化）
   * 精确命中则直接 0 成本判为 `correct`（`score = 100`）；未精确命中时自动入队 `grading_jobs`，交由 Agent 3 判断**语义等价性**（识别同义词、中英文缩写/全称、等价表述）
3. **简答题（`short_answer`）结构化 Rubric 核对**：
   * 升级 Agent 2（`generator.py`）输出：生成简答题时必须附带 `rubric_points`（2~4 条采分点及权重之和为 100）
   * Agent 3 逐条核对用户作答，返回 `verdict`、`score`、`hit_points`、`missed_points` 与不超过 150 字的精简解析
4. **解析篇幅约束**：
   * 在 Agent 3 系统提示词中强制限定解析格式（核心结论 + 最多 3 条精简要点，总字数 ≤ 150 字）

### 3.2 异步批改队列工程化加固（`api/grading_worker.py`）

* **受控并发消费**：Worker 内部维护 `asyncio.Semaphore(worker_concurrency)`，支持多题并发消费同时严格限制最大并发请求数，避免连续快速提交 30 题时触发 API 429 限流
* **指数退避重试**：区分永久性配置/认证错误与瞬时网络/429 错误，瞬时失败后按 `retry_base_delay_sec * (2 ** retry_count) + random.uniform(0, 1)` 退避重试（需在 `grading_jobs` 增加 `next_retry_at` 字段或内存调度延迟），超过 `max_auto_retries` 后标记为 `failed`，保留面板“重新批改”按钮

### 3.3 Prompt Caching 固定前缀与成本台账（`llm_client.py` + `generator.py`）

* **Prompt Caching 前缀锁定**：
  * 重构 `generate_module_questions()` 的消息构造顺序：将「系统角色指令 + JSON Schema 定义 + 当前模块参考资料原文 + 参考题库风格」固定放在不可变的 `system` 消息前缀中，确保同模块多批次生成时前缀逐字一致以命中服务商前缀缓存
  * 将「本批次各题型数量要求 + 已生成题干避重清单」放在末尾 `user` 消息中
* **Token 与缓存台账记录**：
  * `call_llm_text` 与 `call_llm_structured` 支持透传可选的 `usage_context`（`conversation_id`、`quiz_set_id`、`agent_role`）
  * 每次 API 返回后读取 `response.usage`，兼容提取 `prompt_tokens`、`prompt_tokens_details.cached_tokens` / `prompt_cache_hit_tokens`、`completion_tokens`，结合 `config.yaml` 单价估算费用并异步写入 `llm_usage_logs`

### 3.4 错题复盘与 Markdown 导出（`api/routers/review.py` + `quiz_sets.py`）

* **错题本与模块正确率统计**：
  * 聚合当前对话下所有 `verdict IN ('incorrect', 'partial')` 的题目，支持按知识模块与题型筛选
  * 支持在错题本视图点击**“重做本题”**，复用既有 `submit` 链路重新作答并刷新错题状态
  * 按 `knowledge_modules` 统计已作答题数、正确率与平均分
* **Markdown 导出（`doc2drill/exporter.py`）**：
  * 支持按 `scope = 'all' | 'wrong'` 将指定题集格式化为结构清晰的 Markdown 文档（含题集标题、模块归属、题干、选项、用户作答、标准答案、采分点命中与解析）
  * 提供浏览器直接下载接口与保存到 `config.yaml` 所配 `export.local_dir` 本地目录接口

---

## 四、主流程调用示意图

### 4.1 分题型差异化提交与批改流程

```text
quiz_sets.py + grading_worker.py：差异化判题主流程
  │
  └─ submit_answer(quiz_set_id, question_id, user_answer)
       │
       ├─ [选择题] 本地集合/选项精确比对（0 延迟反馈正误）
       │    ├─ 命中标准答案 → 直接置为 graded（0 API 成本；支持按需点击生成解析）
       │    └─ 不匹配 → 立即反馈“回答错误”（verdict="incorrect", score=0）并直接入队异步调用 Agent 3 生成错因解析
       │
       ├─ [填空题] 标准化文本比对（去空格/大小写/全半角）
       │    ├─ 命中标准答案 → 本地直接判对（0 API 成本）
       │    └─ 未精确命中 → 入队 grading_jobs 交由 Agent 3 做语义等价判分
       │
       └─ [简答题] 直接入队 grading_jobs
            → Worker 受 Semaphore 并发控制 + 指数退避重试
            → Agent 3 逐条核对 rubric_points，写回 hit_points / missed_points 与精简解析
```

---

## 五、API 与前端交互增量

### 5.1 新增接口清单

* `POST /api/quiz-sets/{quiz_set_id}/questions/{question_id}/explain`：针对本地秒判答对的选择题按需异步生成详细解析
* `GET /api/conversations/{conversation_id}/usage`：返回当前对话总输入 Token、命中缓存 Token、缓存命中率、输出 Token、估算费用及按 Agent 角色分布统计
* `GET /api/conversations/{conversation_id}/review`：返回当前对话错题列表（支持 `module_id`、`question_type` 筛选）与各模块正确率统计
* `GET /api/quiz-sets/{quiz_set_id}/export?scope=all|wrong`：返回 `.md` 文件下载流
* `POST /api/quiz-sets/{quiz_set_id}/export-local`：将指定题集（全部或错题）写入 `export.local_dir` 指定目录并返回保存路径

### 5.2 前端界面增强

* **顶部 / 侧栏新增“成本与复盘”入口**：
  * **成本统计弹窗/抽屉**：展示当前对话 API 调用次数、缓存命中率进度条、各 Agent Token 消耗与估算费用
  * **错题本与模块正确率抽屉/标签页**：按模块展示正确率条形图，筛选错题并支持在右侧刷题面板直接定位重做
* **右侧做题面板增强**：
  * 选择题提交后立即反馈正误；答错时自动异步加载 Agent 3 错因解析，答对时支持按需点击“生成详细解析”
  * 简答题判分结果卡片分点展示**已命中要点**与**遗漏要点**
  * 面板顶栏增加**“导出 Markdown”**下拉按钮（导出全部题目 / 仅导出错题 / 保存至本地目录）

# DOC2Drill Part A（MVP）详细设计方案

## 一、技术栈与工程结构

### 1.1 技术选型

* **后端**：Python 3.11+、FastAPI、Uvicorn、Pydantic v2、SQLite（`aiosqlite` 异步访问）、OpenAI 兼容异步客户端（`openai.AsyncOpenAI`，支持自定义 `base_url` / `api_key` / `model`）、`loguru`
* **前端**：Next.js（App Router）、React、TypeScript、Tailwind CSS、shadcn/ui（Radix UI）、TanStack Query、Zustand、Axios（全局唯一 `apiClient`）、`react-markdown`
* **质量工具**：后端 `ruff`（rules `E`, `F`, `I`，line-length 88）、`mypy`、`pytest`；前端 `eslint`、`tsc`

### 1.2 目录结构

```text
Doc2Drill/
├─ backend/
│  ├─ api/
│  │  ├─ main.py                 # FastAPI 入口、CORS、全局异常处理、lifespan（建表与 Worker 启动）
│  │  ├─ models.py               # 公共请求/响应 Pydantic 模型
│  │  ├─ grading_worker.py       # 后台异步批改队列消费 Worker
│  │  ├─ quiz_service.py         # Agent 2 后台生题任务编排
│  │  └─ routers/
│  │     ├─ settings.py          # 外接 API 配置读写
│  │     ├─ conversations.py     # 对话 CRUD、详情聚合、资料上传与删除
│  │     ├─ chat.py              # 主对话交互（答疑 / 指令删文件 / 调度出题）
│  │     └─ quiz_sets.py         # 题集查询、提交作答、重试批改
│  ├─ doc2drill/
│  │  ├─ exceptions.py           # Doc2DrillError 领域异常体系
│  │  ├─ database.py             # SQLite 连接管理与建表迁移
│  │  ├─ llm_client.py           # OpenAI 兼容客户端封装、error 分类与 thinking 标签清洗
│  │  └─ agents/
│  │     ├─ planner.py           # Agent 1：模块划分、资料答疑、意图识别与出题分配
│  │     ├─ generator.py         # Agent 2：按模块串行生成结构化题目与答案线索
│  │     └─ grader.py            # Agent 3：基于题干、答案线索与作答执行批改
│  └─ pyproject.toml
└─ frontend/
   └─ src/
      ├─ app/
      │  ├─ layout.tsx             # 全局 Provider 嵌套（QueryProvider、Toaster）
      │  └─ page.tsx               # 三栏工作台主入口
      ├─ components/
      │  ├─ sidebar/               # 左侧对话历史栏
      │  ├─ chat/                  # 中间主对话区、顶部资料与模块状态栏、题集卡片
      │  ├─ drill/                 # 右侧 Artifact 做题面板（支持分栏与全屏占满）
      │  └─ settings/              # 外接 LLM API 设置弹窗
      └─ lib/
         ├─ api/                   # apiClient 单例与各资源 API 封装
         ├─ hooks/                 # TanStack Query Hooks（含题集轮询与提交）
         ├─ stores/                # Zustand 持久化状态（当前对话、右侧面板展开/全屏）
         └─ types/                 # 前后端对齐的 TypeScript DTO 接口
```

---

## 二、SQLite 数据库设计

Part A 使用单文件本地 SQLite 数据库（`backend/data/doc2drill.db`），服务启动时自动执行建表与初始化：

1. **`llm_settings`**（本地单条配置记录）
   * `id` (INTEGER PK, 固定为 1)
   * `base_url` (TEXT)
   * `api_key` (TEXT)
   * `default_model` (TEXT)
   * `agent1_model` (TEXT, 可空，Part A 默认复用 `default_model`，为 Part C 预留)
   * `agent2_model` (TEXT, 可空，为 Part C 预留)
   * `agent3_model` (TEXT, 可空，为 Part C 预留)
   * `updated_at` (TEXT)

2. **`conversations`**（对话空间）
   * `id` (TEXT PK, UUID)
   * `title` (TEXT)
   * `created_at` (TEXT)
   * `updated_at` (TEXT)

3. **`documents`**（对话关联资料）
   * `id` (TEXT PK, UUID)
   * `conversation_id` (TEXT FK → `conversations.id` ON DELETE CASCADE)
   * `filename` (TEXT)
   * `content_text` (TEXT)
   * `char_count` (INTEGER)
   * `created_at` (TEXT)

4. **`knowledge_modules`**（Agent 1 规划的知识模块分批）
   * `id` (TEXT PK, UUID)
   * `conversation_id` (TEXT FK → `conversations.id` ON DELETE CASCADE)
   * `title` (TEXT)
   * `summary` (TEXT)
   * `source_doc_ids` (TEXT, JSON 数组)
   * `sort_order` (INTEGER)
   * `created_at` (TEXT)

5. **`messages`**（对话消息流）
   * `id` (TEXT PK, UUID)
   * `conversation_id` (TEXT FK → `conversations.id` ON DELETE CASCADE)
   * `role` (TEXT: `user` / `assistant`)
   * `content` (TEXT)
   * `message_type` (TEXT: `text` / `quiz_card`)
   * `quiz_set_id` (TEXT, 可空，关联生成的题集卡片)
   * `created_at` (TEXT)

6. **`quiz_sets`**（生成的题集产物）
   * `id` (TEXT PK, UUID)
   * `conversation_id` (TEXT FK → `conversations.id` ON DELETE CASCADE)
   * `title` (TEXT)
   * `total_count` (INTEGER)
   * `status` (TEXT: `generating` / `ready` / `failed`)
   * `error_message` (TEXT, 可空)
   * `created_at` (TEXT)

7. **`questions`**（题目明细）
   * `id` (TEXT PK, UUID)
   * `quiz_set_id` (TEXT FK → `quiz_sets.id` ON DELETE CASCADE)
   * `module_id` (TEXT, 可空)
   * `module_title` (TEXT)
   * `question_type` (TEXT: `single_choice` / `multiple_choice` / `fill_blank` / `short_answer`)
   * `stem` (TEXT)
   * `options` (TEXT, JSON 数组，选择题使用，格式如 `["A. ...", "B. ..."]`)
   * `correct_answer` (TEXT, JSON 序列化，统一支持单选字符串、多选/多空数组或简答参考答案)
   * `answer_hint` (TEXT, 简短答案线索/采分要点)
   * `sort_order` (INTEGER)

8. **`question_attempts`**（用户作答与批改结果）
   * `id` (TEXT PK, UUID)
   * `question_id` (TEXT UNIQUE FK → `questions.id` ON DELETE CASCADE)
   * `quiz_set_id` (TEXT FK → `quiz_sets.id` ON DELETE CASCADE)
   * `user_answer` (TEXT, JSON 序列化)
   * `grading_status` (TEXT: `unanswered` / `queued` / `grading` / `graded` / `failed`)
   * `verdict` (TEXT, 可空: `correct` / `partial` / `incorrect`)
   * `score` (INTEGER, 可空: 0~100)
   * `explanation` (TEXT, 可空)
   * `error_message` (TEXT, 可空)
   * `submitted_at` (TEXT, 可空)
   * `graded_at` (TEXT, 可空)

9. **`grading_jobs`**（异步批改持久化队列）
   * `id` (TEXT PK, UUID)
   * `attempt_id` (TEXT FK → `question_attempts.id` ON DELETE CASCADE)
   * `question_id` (TEXT)
   * `status` (TEXT: `queued` / `running` / `done` / `failed`)
   * `retry_count` (INTEGER, 默认 0)
   * `created_at` (TEXT)
   * `updated_at` (TEXT)

---

## 三、主从三 Agent 职责与核心 Schema

### 3.1 Agent 1（主 Agent：规划、答疑与调度）

* **模块规划（`replan_modules`）**：在上传或删除资料后触发；读取当前对话全部 `documents`，输出 `ModulePlanOutput`（2~5 个知识模块，含 `title`、`summary`、`source_doc_ids`），覆盖写入 `knowledge_modules`
* **对话路由（`handle_user_message`）**：接收用户消息 + 最近对话上下文 + 当前模块清单 + 资料原文，输出结构化决策：
  * `intent = "qa"`：基于已上传资料直接生成学习答疑回复
  * `intent = "delete_document"`：提取目标 `doc_ids`，删除对应 `documents` 记录并触发 `replan_modules`，在回复中确认已移除的文件与新模块划分
  * `intent = "generate_quiz"`：校验总题量（10~20 题）与题型配比（`single_choice` / `multiple_choice` / `fill_blank` / `short_answer`），生成按模块分配的 `QuizDispatchPlan`，创建 `quiz_sets(status="generating")` 与 `messages(message_type="quiz_card")` 后在后台启动 Agent 2

### 3.2 Agent 2（子 Agent：按模块串行出题）

* 接收单个模块的资料内容、该模块分配的各题型数量及用户附加要求
* 输出 `ModuleQuestionsOutput`，由 Pydantic 校验每道题的 `question_type`、`stem`、`options`（选择题必填）、`correct_answer`、`answer_hint`；若 JSON 解析或 Schema 校验失败，自动携带错误信息重试最多 2 次
* 全部模块生成完毕后批量写入 `questions` 与初始 `question_attempts(grading_status="unanswered")`，并将 `quiz_sets.status` 更新为 `ready`

### 3.3 Agent 3（子 Agent：异步批改与解析）

* 输入仅包含：`question_type`、`stem`、`options`（若有）、`correct_answer`、`answer_hint`、`user_answer`（不传入原始学习资料，保持低 Token 开销）
* 输出 `GradingOutput`：`verdict`（`correct` / `partial` / `incorrect`）、`score`（0~100）、`explanation`（精简解析）
* Worker 从 `grading_jobs` 拉取任务执行，成功则写回 `question_attempts(grading_status="graded")`；异常时最多自动重试 1 次，仍失败则标记 `failed`

---

## 四、主流程调用示意图

### 4.1 资料变更与对话出题主流程

```text
chat.py / conversations.py：资料管理与对话调度主流程
  │
  ├─ [上传或删除资料] upload_document(...) / delete_document(...)
  │    校验累计字数 ≤ 10,000 字（上传时），更新 SQLite documents 表
  │    → 调用 Agent 1 replan_modules(...) 重新划分 2~5 个模块并落库
  │
  └─ [发送对话消息] send_chat_message(...)
       保存用户消息，调用 Agent 1 识别意图并读取当前资料与模块
       │
       ├─ intent == "qa" ──→ 直接基于资料生成答疑文本并落库返回
       │
       ├─ intent == "delete_document" ──→ 删除指定文档 → 调用 replan_modules(...) → 返回更新后模块说明
       │
       └─ intent == "generate_quiz"
            创建 quiz_sets(generating) 与 quiz_card 消息并立即返回前端
            → 后台异步任务调度 Agent 2 按模块串行生成题目（含 Pydantic 校验重试）
            → 全部落库后更新 quiz_sets.status = "ready"
```

### 4.2 右侧做题与后台异步批改主流程

```text
quiz_sets.py + grading_worker.py：无阻塞作答与异步批改主流程
  │
  ├─ [前台提交答案] submit_answer(quiz_set_id, question_id, user_answer)
  │    更新 question_attempts(grading_status="queued") 并插入 grading_jobs
  │    → 立即返回成功（响应 < 100 ms），前端无缝切入下一题
  │
  └─ [后台 Worker 循环] grading_worker.run_forever()
       轮询 grading_jobs(status="queued") → 标记为 running / grading
       → 调用 Agent 3 grade_attempt(...)（仅传题目 + 答案线索 + 用户作答）
       → 写回 verdict / score / explanation 与 graded 状态
       → 前端通过 TanStack Query 定时轮询静默刷新题卡状态
```

---

## 五、REST API 接口清单

| **方法与路径** | **用途** | **关键请求 / 响应说明** |
| -------------- | -------- | ----------------------- |
| `GET /api/settings` | 获取 LLM 配置 | 返回 `base_url`、`default_model`、`has_api_key`（不返回明文 Key，仅返回脱敏掩码） |
| `PUT /api/settings` | 保存 LLM 配置 | 接收 `base_url`、`api_key`（留空则保留原值）、`default_model` 等 |
| `GET /api/conversations` | 获取对话列表 | 按 `updated_at` 倒序返回历史对话 |
| `POST /api/conversations` | 新建对话 | 创建空对话并返回对话对象 |
| `PATCH /api/conversations/{id}` | 重命名对话 | 更新 `title` |
| `DELETE /api/conversations/{id}` | 删除对话 | 级联删除关联资料、模块、消息、题集与作答记录 |
| `GET /api/conversations/{id}/detail` | 获取对话全量详情 | 聚合返回 `conversation`、`documents`、`modules`、`messages`、`quiz_sets` 摘要 |
| `POST /api/conversations/{id}/documents` | 上传资料 | 支持 `.txt` / `.md` 文件或纯文本，单对话累计上限 10,000 字，触发 Agent 1 更新模块 |
| `DELETE /api/conversations/{id}/documents/{doc_id}` | 手动删除资料 | 删除记录并触发 Agent 1 重新规划模块 |
| `POST /api/conversations/{id}/chat` | 发送对话消息 | 返回用户消息与助手回复；若包含 `quiz_card` 则附带 `quiz_set_id` |
| `GET /api/quiz-sets/{quiz_set_id}` | 获取题集与作答状态 | 返回题集元信息、全部题目及每题当前 `attempt`（含批改状态与解析） |
| `POST /api/quiz-sets/{quiz_set_id}/questions/{question_id}/submit` | 提交单题作答 | 持久化作答并将批改任务入队，立即返回 `queued` 状态 |
| `POST /api/quiz-sets/{quiz_set_id}/questions/{question_id}/retry-grade` | 手动重试批改 | 仅当 `grading_status == "failed"` 时重新入队 |

---

## 六、前端三栏工作台与交互设计

1. **整体布局（PC 端自适应三栏）**
   * **左侧边栏**：新建对话按钮、历史对话列表（支持切换、内联重命名、删除）、底部“API 设置”入口
   * **中间主对话区**：
     * 顶部**资料与模块状态栏**（可折叠）：显示当前已上传文件名、总字数进度（`x / 10,000 字`）、每份文件右侧的手动删除按钮，以及 Agent 1 规划出的知识模块标签（悬停或展开查看模块摘要）
     * 中部对话消息列表：Markdown 渲染答疑内容；遇到 `quiz_card` 消息时渲染可点击卡片（显示标题、题量与 `生成中 / 已就绪 / 失败` 状态；存在 `generating` 题集时自动每 2 秒轮询详情直至就绪）
     * 底部输入区：支持 `.txt` / `.md` 文件选择上传与多行文本发送
   * **右侧 Artifact 做题面板**：
     * 未选中题集卡片时隐藏，中间对话区居中铺开；点击任意题集卡片后在右侧分栏展开
     * 面板顶栏提供**“占满聊天区域（全屏）”**与**“收起面板”**按钮
     * 顶部题卡导航条：按题号展示圆点/方格状态（未作答、批改中旋转指示、正确绿色、部分正确黄色、错误红色、失败重试标识），支持任意跳题
     * 答题交互：单选（Radio）、多选（Checkbox）、填空（Input）、简答（Textarea）；点击“提交并下一题”后前端立即切入下一题，后台异步提交并在存在 `queued` / `grading` 题目时每 2 秒静默轮询刷新题卡状态
     * 解析区：任意题目状态变为 `graded` 后，切回该题即可查看得分、判定结论与文字解析；`failed` 时显示“重新批改”按钮

---

## 七、异常边界与重启恢复约定

* **领域异常映射**：`NotFoundError` → 404、`InvalidInputError` → 400（如资料超 1 万字、文件格式非 txt/md）、`ConfigurationError` → 422（未配置 API Key 或模型）、`RateLimitError` → 429、`ExternalServiceError` → 502、`DatabaseOperationError` → 500
* **服务重启恢复**：
  * 后端启动时扫描 `grading_jobs`，将遗留的 `running` 任务重置为 `queued`（对应 `question_attempts` 重置为 `queued`），由 Worker 自动接续批改
  * 后端启动时将遗留在 `generating` 状态的 `quiz_sets` 标记为 `failed`（提示“服务中断，请重新发起出题”），避免前端卡片永久处于加载状态

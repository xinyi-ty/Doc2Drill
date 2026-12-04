# DOC2Drill Part B（规模化资料处理与批量出题引擎）详细设计方案

## 一、技术栈增量与配置扩展

### 1.1 新增后端依赖

* **文档解析**：`pymupdf`（PDF 文本与标题层级提取）、`python-docx`（DOCX 段落与表格提取）、`python-pptx`（PPTX 幻灯片标题、正文与备注提取）
* **轻量查重计算**：`scikit-learn` 或纯 Python / `numpy` 实现的 TF-IDF + 字符 N-gram 余弦相似度与 Jaccard 相似度（本地零外接模型开销，同时预留 Embedding 向量扩展接口）

### 1.2 `config.yaml` 新增配置项

```yaml
documents:
  max_conversation_chars: 250000
  allowed_extensions:
    - .txt
    - .md
    - .pdf
    - .docx
    - .pptx
  chunk_size_chars: 4000
  chunk_overlap_chars: 300

quiz_generation:
  min_questions: 1
  max_questions: 200
  batch_size: 8
  max_concurrent_batches: 3
  dedup_similarity_threshold: 0.78
  max_gap_fill_rounds: 2
```

---

## 二、SQLite 数据库增量设计

在 Part A 现有表结构基础上新增 3 张表，并对 `documents` 与 `quiz_sets` 做兼容扩展（通过 `database.py` 启动迁移安全添加列）：

1. **`documents` 表扩展**
   * 新增 `doc_role` (TEXT, 默认 `'study_material'`，可选 `'reference_bank'` 用于区分学习资料与参考题库)
   * 新增 `doc_summary` (TEXT, 可空，存储单文档结构化摘要供增量规划复用)

2. **`document_chunks`**（文档切片表，支撑两阶段规划与局部增删）
   * `id` (TEXT PK, UUID)
   * `document_id` (TEXT FK → `documents.id` ON DELETE CASCADE)
   * `conversation_id` (TEXT FK → `conversations.id` ON DELETE CASCADE)
   * `chunk_index` (INTEGER)
   * `heading_path` (TEXT, 保留章节标题层级)
   * `content_text` (TEXT)
   * `chunk_summary` (TEXT, 阶段 1 生成的切片摘要)
   * `char_count` (INTEGER)
   * `created_at` (TEXT)

3. **`reference_profiles`**（参考题库风格与已考清单）
   * `id` (TEXT PK, UUID)
   * `conversation_id` (TEXT UNIQUE FK → `conversations.id` ON DELETE CASCADE)
   * `style_summary` (TEXT, 提问方式、干扰项特征、难度档位描述)
   * `covered_topics` (TEXT, JSON 数组，已有考点清单，用于避重与查重)
   * `sample_stems` (TEXT, JSON 数组，提取的典型题干片段用于文本查重)
   * `updated_at` (TEXT)

4. **`knowledge_modules` 表扩展**
   * 新增 `source_chunk_ids` (TEXT, JSON 数组，精确绑定该模块对应的 `document_chunks.id` 列表，避免 Agent 2 出题时重复读取整份大文档)

4. **`quiz_sets` 表扩展**
   * `status` 扩展为：`generating` / `ready` / `partial_failed` / `failed`
   * 新增 `completed_batches` (INTEGER, 默认 0) 与 `total_batches` (INTEGER, 默认 0)，用于前端实时展示生成进度（如 `6 / 12 批`）

5. **`quiz_batches`**（最小持久化出题批次单元，支撑断点续传）
   * `id` (TEXT PK, UUID)
   * `quiz_set_id` (TEXT FK → `quiz_sets.id` ON DELETE CASCADE)
   * `module_id` (TEXT)
   * `module_title` (TEXT)
   * `batch_index` (INTEGER)
   * `single_choice_count` (INTEGER)
   * `multiple_choice_count` (INTEGER)
   * `fill_blank_count` (INTEGER)
   * `short_answer_count` (INTEGER)
   * `is_gap_fill` (INTEGER, 0=常规批次, 1=查重剔除后的补缺批次)
   * `status` (TEXT: `pending` / `running` / `completed` / `failed`)
   * `error_message` (TEXT, 可空)
   * `created_at` (TEXT)
   * `updated_at` (TEXT)

6. **`questions` 表扩展**
   * 新增 `batch_id` (TEXT, 可空，关联所属 `quiz_batches.id`，便于断点续传时避免重复落库或局部回滚)

---

## 三、核心模块与 Agent 升级设计

### 3.1 多格式文档解析与清洗层（`doc2drill/parsers.py`）

* 统一入口 `parse_document(filename: str, raw_bytes: bytes) -> ParsedDocument`：
  * **Markdown / TXT**：UTF-8 解码，保留标题与代码块
  * **PDF**：使用 `pymupdf` 逐页提取文本，依据字体大小/加粗启发式识别章节标题并转为 Markdown `#` 层级，清洗页眉页脚与多余空行
  * **DOCX**：使用 `python-docx` 遍历段落样式（`Heading 1/2/3` 转为 `#/##/###`）与表格（转为 Markdown 表格）
  * **PPTX**：使用 `python-pptx` 按页提取幻灯片标题、文本框正文与演讲者备注（按 `## Slide N: 标题` 组织）
* 切片器 `chunk_document(text, chunk_size, overlap)`：优先按 Markdown 标题边界切分，超长章节再按段落滑窗切分，保证每个切片携带 `heading_path` 上下文

### 3.2 Agent 1 升级：两阶段规划、增量更新与参考题库融合

* **阶段 1（切片摘要生成）**：
  * 仅针对**新上传且尚未摘要的文档**并发执行（受 `Semaphore` 控制），将每个切片浓缩为结构化要点摘要并写入 `document_chunks.chunk_summary`，再汇总生成该文档的 `doc_summary`
  * 删除某份文件时直接级联删除其 `document_chunks`，无需重跑其余未改动文档的切片摘要
* **阶段 2（基于全局摘要的模块归类）**：
  * 读取当前对话全部 `study_material` 的 `doc_summary` 与各切片 `heading_path`、`chunk_summary`，划分 **3~10 个知识模块**并写入 `knowledge_modules`（精确记录 `source_chunk_ids`），彻底突破单次上下文长度限制
* **大文档答疑（QA 轻量切片召回）**：
  * 当对话资料总字数较大时，Agent 1 答疑不再塞入全量原文，而是使用“全局模块摘要 + TF-IDF 召回最相关的 Top-K 原文切片”组织上下文，兼顾答疑准确度与 Token 成本
* **参考题库解析（`doc_role == 'reference_bank'`）**：
  * 上传参考题库后不混入学习资料模块，而是单独触发 `extract_reference_profile()`，提炼出题风格、干扰项特征、难度分布与已有考点/题干样本，写入 `reference_profiles`
* **出题蓝图升级**：
  * `QuizDispatchPlan` 支持 `1~200` 题，按模块与单批上限（默认 `batch_size = 8`）拆分为多个 `quiz_batches` 记录

### 3.3 Agent 2 升级：分批并发出题与断点续传（`api/quiz_service.py`）

* **受控并发**：使用 `asyncio.Semaphore(max_concurrent_batches)` 并发执行当前 `quiz_set` 下所有 `status == 'pending'` 的批次
* **以批次为最小持久化单元**：
  * 每个批次内部调用 `generate_module_questions`（传入对应模块原文切片 + 参考题库风格摘要 + 当前题集已有题干避重摘要）
  * 批次通过 Pydantic 校验后**立即开启事务落库**该批 `questions` 与初始 `question_attempts`，同时将 `quiz_batches.status` 置为 `completed` 并递增 `quiz_sets.completed_batches`
  * 若某批次达到重试上限仍失败，仅将该批次标记为 `failed`；整轮结束若有未完成批次，则将 `quiz_sets.status` 置为 `partial_failed`（已完成批次的题目完整保留）
* **断点续传（Resume）**：
  * 服务重启恢复时，将中断在 `running` 的 `quiz_batches` 重置为 `pending`，将 `generating` 的 `quiz_sets` 标记为 `partial_failed`
  * 用户点击卡片上的**“继续生成”**（调用 `POST /api/quiz-sets/{id}/resume`）时，系统仅筛选 `status IN ('pending', 'failed')` 的批次将其重置为 `pending` 并续跑，**零重复消耗已完成批次的 Token**

### 3.4 题目去重与缺口补齐（`doc2drill/dedup.py`）

* **查重比对范围**：
  1. 本次 `quiz_set` 跨批次新生成的题目之间
  2. 同对话下历史 `quiz_sets` 的已有题干
  3. 当前对话 `reference_profiles.sample_stems` 中的参考题库原题
* **查重算法**：对题干做中文分词/字符 bigram + 英文词袋标准化后，计算余弦相似度与 Jaccard 相似度；超过 `dedup_similarity_threshold`（默认 `0.78`）即判定为高度雷同并自动剔除
* **缺口定向补齐**：
  * 常规批次全部完成后，统计被查重剔除的各模块/各题型缺口数量
  * 若存在缺口且未超过 `max_gap_fill_rounds`（默认 2 轮），自动生成 `is_gap_fill = 1` 的补缺批次（在 Prompt 中显式附上被剔除或已覆盖的考点摘要以引导换角度出题），确保最终入库有效题量达标

---

## 四、主流程调用示意图

### 4.1 规模化多格式文档增量规划流程

```text
conversations.py：多格式资料上传与两阶段规划流程
  │
  ├─ upload_documents(files, doc_role)
  │    批量调用 parsers.py 解析 PDF / DOCX / PPTX / MD / TXT
  │    → 校验总字数 ≤ 250,000 字，写入 documents 与 document_chunks
  │    │
  │    ├─ doc_role == "reference_bank"
  │    │    → 调用 Agent 1 extract_reference_profile(...) 更新风格与考点清单
  │    │
  │    └─ doc_role == "study_material"
  │         → 阶段 1：并发为新增切片生成 chunk_summary 与 doc_summary
  │         → 阶段 2：基于全部有效文档摘要重规划 knowledge_modules
```

### 4.2 分批并发出题、查重补缺与断点续传流程

```text
quiz_service.py：大规模批量出题与断点续传主流程
  │
  ├─ dispatch_quiz_set(...) / resume_quiz_set(quiz_set_id)
  │    将模块配额拆分为多个 quiz_batches（每批 5~10 题）并落库
  │    → 若为续传，仅挑选 pending / failed 批次重置为 pending
  │
  ├─ Semaphore 并发执行各待跑批次
  │    → 调用 Agent 2 生成单批题目（注入模块切片 + 参考题库风格 + 避重摘要）
  │    → 立即写入 questions（绑定 batch_id）并更新 batch.status = "completed"
  │
  ├─ deduplicate_and_check_gaps(quiz_set_id)
  │    与同题集、同对话历史题及参考题库比对相似度，剔除雷同题
  │    → 若存在缺口且轮次 ≤ max_gap_fill_rounds，追加补缺批次并继续执行
  │
  └─ 全部批次完成 → quiz_sets.status = "ready"（若有失败批次则标为 "partial_failed"）
```

---

## 五、API 与前端交互增量

### 5.1 新增与调整接口

* `POST /api/conversations/{id}/documents`：支持一次上传多个文件（`files: list[UploadFile]`）以及 `doc_role` 参数（`study_material` 或 `reference_bank`）
* `POST /api/quiz-sets/{quiz_set_id}/resume`：触发断点续传，仅重跑 `pending` / `failed` 批次
* `GET /api/conversations/{id}/detail`：返回体补充 `reference_profile` 状态以及每个 `quiz_set` 的 `completed_batches` / `total_batches`

### 5.2 前端界面增强

* **资料与分批状态栏**：
  * 字数进度条上限更新为 `250,000 字`
  * 区分展示**学习资料**与**参考题库**（支持上传多文件及分别删除）
  * 上传按钮旁增加“上传参考题库”选项（或上传弹窗勾选文件角色）
* **题集卡片与右侧做题面板**：
  * 出题中卡片实时展示批次进度（如 `生成中 4 / 12 批`）
  * 若因网络/限流中断进入 `partial_failed`，卡片与右侧面板均显示已完成题量与**“继续生成（断点续传）”**按钮，点击后无缝补跑剩余批次

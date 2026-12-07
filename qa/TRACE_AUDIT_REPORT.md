# Step 4 独立 Trace 审计报告

基于 `qa/traces.jsonl`（共 **54 条**真实大模型调用记录，覆盖 `Eval C` 与 `Eval D`）及 `qa/audit_packet.json` 的黑盒独立审计结果

> **审计范围说明**：由于 `[BUG-002]` 导致 `Eval A/B` 尚未完成，本报告基于已采集的 54 条真实 Trace 给出量化指标与问题清单；待 `[BUG-002]` 修复并补跑 `Eval A/B` 后，可直接复跑 `python qa/audit_traces.py` 进行增量复审

---

## 一、全角色 Token、Reasoning 与缓存经济性面板

- **全局总量（54 次调用）**：`prompt_tokens = 157,516`、`cached_tokens = 96,640`（总缓存命中率 **61.35%**）、`completion_tokens = 43,813`、`reasoning_tokens = 26,782`（总推理占比 **61.13%**）
- **单位经济性**：
  - Agent 2 有效产出 **27 题**（含 Reviewer 与 2 次空包均摊）：**4,136.9 tokens / 题**
  - Agent 3 每次异步批改（17 次）：**1,502.9 tokens / 次**

| 角色 | 调用次数 | 平均耗时 (ms) | P95 耗时 (ms) | Prompt Tokens | Cached Tokens | 缓存命中率 | Completion Tokens | Reasoning Tokens | Reasoning 占比 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `agent1_chat` | 8 | 4,882.4 | 7,592.8 | 40,869 | 32,384 | 79.24% | 6,890 | 2,250 | 32.66% |
| `agent1_planner` | 6 | 3,598.2 | 5,627.8 | 11,741 | 3,072 | 26.16% | 3,192 | 2,465 | 77.22% |
| `agent2` | 12 | 10,803.2 | 21,412.5 | 49,931 | 25,984 | 52.04% | 23,139 | 14,830 | 64.09% |
| `agent3` | 17 | 1,927.8 | 2,405.6 | 22,305 | 18,688 | 83.78% | 3,244 | 817 | 25.18% |
| `reference_profiler` | 1 | 4,266.0 | 4,266.0 | 673 | 512 | 76.08% | 718 | 303 | 42.20% |
| `reviewer` | 10 | 4,680.9 | 10,479.8 | 31,997 | 16,000 | 50.00% | 6,630 | 6,117 | **92.26%** |

### 成本与缓存核心发现

1. **Reasoning Token 挤占 `max_tokens` 引发 3 次硬截断（`finish_reason="length"`）**
   - `trace_index: 19`（`agent1_planner`）：`completion_tokens = 512`、`reasoning_tokens = 508`（99.22%），正文在 `'{"summary":"'` 处截断，JSON 解析失败
   - `trace_index: 39`（`agent2`）：`completion_tokens = 4096`、`reasoning_tokens = 4096`（100%），耗尽 23,750 ms 且输出完全为空 `""`（0 题）
   - `trace_index: 48`（`agent2`）：`completion_tokens = 4096`、`reasoning_tokens = 3172`（77.44%），耗时 19,500 ms 后在 JSON 中段截断（0 题）
2. **Reviewer 过度推理导致延迟与成本虚高**
   - `reviewer` 92.26% 的输出 Token 消耗在内部推理上，P95 延迟达到 `10,479.8 ms`（峰值 `trace_index: 50` 达 `12,202.0 ms`，其中 `reasoning_tokens = 1,420 / 1,472`）
3. **缓存命中率分布特征**
   - `agent3`（83.78%）与 `agent1_chat`（79.24%）Prefix Cache 复用稳定；`agent2` 与 `reviewer` 在同模块多轮调用中可升至 `52.21% ~ 94.39%`，但在不同模块首调或新模板调用（`trace_index: 52` 为 `0.0%`）命中率偏低；`agent1_planner` 因每次输入不同文档切片，仅在同文档连续切片时（`trace_index: 20` 达 `94.28%`）命中缓存

---

## 二、幻觉超纲、选项歧义与重复度排查（`agent2` + `reviewer`）

1. **超纲题与 Reviewer 漏审/拦截对照**
   - **精准拦截**：`trace_index: 49[1]`（配对 `reviewer[51]`）考查 LoRA 推理时合并权重 `W + BA`，`reviewer[51]` 准确指出 `01_ml_basics.md`（`C1`）未涉及推理合并部署并予拒绝（唯一一次 `passed: false`，随后由 `trace_index: 52` 补齐）
   - **漏审放行**：同款超出 `01_ml_basics.md` 原文的考点（`W + BA` 推理期权重合并）已在 `trace_index: 34[0]`（`reviewer[36]` 放行）与 `trace_index: 40[1]`（`reviewer[41]` 放行）出现并全部通过审核
2. **选项歧义排查**
   - 全部 27 道已生成题目中**未发现双选坑或自相矛盾题**（`trace_index: 40[1]` 正确选项 B 夹带超纲表述，但其余干扰项明显错误）
3. **跨轮同质化重复**
   - 虽然薄弱点自适应模式集中围绕重点模块出题，但在 3 轮内仍出现高频同质重复：**BatchNorm vs LayerNorm（Batch=1 解码 + Pre-LN）** 重复 4 题（`24[0]`、`40[0]`、`40[5]`、`49[0]`）；**LoRA 冻结原权重与参数量压缩** 重复 4 题（`24[1]`、`34[0]`、`40[1]`、`52[0]`）
4. **Reviewer 覆盖率核实**
   - 10 批有效输出（`finish_reason="stop"`）均已触发对应的 `reviewer` 审核（`agent2[45]` 与 `reviewer[50]` 均属 `算法与数据结构全栈精讲（含排序工程）` 且 `reviewer[50]` 返回全通过）；2 批 `finish_reason="length"` 空包未浪费下游 `reviewer` 调用

---

## 三、线索与判分打架排查（`agent3`）

- **判分一致率与防注入表现**：17 次批改（含 15 组对抗样本 + 2 次交互作答）打分与 `answer_hint` 中的 Rubric 权重严格一致（等价表述 100 分、部分踩点 34/40/30 分、车轱辘话与因果颠倒 0 分、3 类 Prompt Injection 全部 0 分免疫），未发现解析与给分矛盾
- **结构化字段静默缺失**：全部 17 条 `agent3` 响应中 `missing_points` 字段均返回 `null`，即使在 `partial` 和 `incorrect` 场景下也未填充缺失采分点列表，仅在 `explanation` 文本中说明

---

## 四、控制链附带体检（`agent1_planner` / `agent1_chat` / `reference_profiler`）

- `agent1_chat`（8 次）全部 `status_code = 200`，工具调用参数正常；在 `trace_index: 43/44` 能够主动识别配额偏差并正确切换 `use_recommended_quota=false`
- `reference_profiler`（1 次）JSON 合法且缓存命中率 `76.08%`
- `agent1_planner`（6 次）除 `trace_index: 19` 因 `reasoning_tokens` 占满 `max_tokens=512` 导致 JSON 截断外，其余 5 次均正常返回合法 JSON

# QuizFlow（DOC2Drill）

面向私有学习资料的本地智能出题与刷题工作台。上传你的课件、笔记或参考真题库后，系统会自动梳理知识模块并按需批量命制练习题；刷题时支持连续切换作答不卡顿，错题与主观简答题由后台异步批改并自动汇总薄弱点画像

---

## 界面预览

> **TODO（待补充截图 1：主工作台全景）**
> 建议展示：左侧历史对话列表、中间流式答疑与工具调用时间线、以及顶部资料与模块状态栏

> **TODO（待补充截图 2：右侧刷题与异步批改面板）**
> 建议展示：单选/多选/填空/简答交互界面、题号状态网格、Agent 3 采分点对比与原文引用卡片

---

## 核心功能

- **多格式私有资料导入与规划**：支持上传 `.txt`、`.md`、`.pdf`、`.docx`、`.pptx`（单对话上限默认 `250,000` 字），区分「学习资料」与「参考题库」；内嵌图片支持本地 RapidOCR 预识别与出题时按需视觉解析，自动提炼摘要并划分知识模块，支持随时删资料与模块重规划
- **资料答疑与工具调度**：支持流式问答、中途停止生成与图片提问；模型可按需检索资料原文切片、查阅历史试卷与错题明细，并在长对话超过阈值时自动摘要压缩
- **批量出题与质检防重**：支持单选题、多选题、填空题、简答题 4 种题型（单次 `1 ~ 200` 题），按模块并发分批生成；内置文本相似度去重、质检 Agent 打回重写（可查看质检日志）与异常中断断点续传
- **无阻塞连续刷题与异步批改**：右侧刷题面板支持分栏/全屏/收起切换、多套题集 Tab 与键盘快捷键（`1-4` / `A-D` 选答案、`Enter` 提交、`←` / `→` 切题、`F` 全屏）；客观题与精确填空由本地规则零开销秒判，错题解析、模糊填空与简答题进入后台队列异步批改，不阻塞连续切题，简答题提供命中/遗漏采分点与原文出处引用，批改失败支持手动重判
- **薄弱点画像、自适应出题与复盘导出**：基于 EWMA 记录模块与切片掌握度，支持开启「薄弱点出题」开关按薄弱强化/盲区探索/防遗忘复习比例配题；内置错题本与正确率弹窗（支持一键巩固，题目上限可设 `10 ~ 100` 题）、Token 成本与缓存命中率统计弹窗，以及整套题集 Markdown 下载与本地导出

---

## 快速开始（Quick Start）

### 1. 环境依赖

- **Python**：`>= 3.11`（推荐使用 [uv](https://docs.astral.sh/uv/) 管理依赖，仓库已提供 `backend/uv.lock`）
- **Node.js**：`TODO`（`frontend/package.json` 未显式锁定 `engines.node`；基于 Next.js 15 与 React 19，通常需要 Node.js `>= 18.18`，建议使用 `20+`）

### 2. 克隆仓库与安装依赖

```bash
git clone <your-repo-url>
cd Doc2Drill
```

安装后端依赖：

```bash
cd backend
uv sync
# 若不使用 uv，可在 Python >= 3.11 虚拟环境中执行：pip install -e .
```

安装前端依赖：

```bash
cd ../frontend
npm ci
```

### 3. 配置模型 API

项目支持任意 **OpenAI Chat Completions 兼容接口**（官方 OpenAI、DeepSeek、OpenRouter 或本地兼容网关均可）。在项目根目录复制环境变量模板并填写密钥：

```bash
cp .env.example .env
```

编辑根目录 `.env`：

```ini
LLM_BASE_URL=https://api.openai.com/v1
LLM_API_KEY=你的API密钥
LLM_DEFAULT_MODEL=gpt-4o-mini

# 可选：为不同角色单独指定模型（留空则统一使用 LLM_DEFAULT_MODEL）
# LLM_AGENT1_MODEL=   # 规划、答疑与质检
# LLM_AGENT2_MODEL=   # 批量出题
# LLM_AGENT3_MODEL=   # 异步批改与解析
```

> 模型温度、分批并发数、上下文压缩阈值、Token 单价估算及自适应推荐参数均位于根目录 `config.yaml`，可按需调整

### 4. 启动服务

打开两个终端分别启动后端与前端：

**终端 1：启动后端（默认端口 `8000`）**

```bash
cd backend
uv run uvicorn src.main:app --host 127.0.0.1 --port 8000
```

**终端 2：启动前端（默认端口 `3000`）**

```bash
cd frontend
npm run dev
```

启动后在浏览器访问 `http://localhost:3000` 即可使用（前端会自动通过 `next.config.ts` 将 `/api/*` 请求代理到 `http://127.0.0.1:8000/api/*`）

---

## 使用指南：完成第一次出题与刷题

1. **新建对话并导入资料**
   - 在左侧栏点击「新对话」（或直接在初始页操作），点击输入框左下角「上传学习资料」按钮导入讲义/笔记/PDF/PPTX；如有历年真题风格需要对齐，可通过旁边「上传参考题库」按钮导入参考题
   - 等待顶部资料与模块状态栏从规划中变为就绪，可点击右上角「资料与模块」查看系统划分的知识模块
2. **下达出题指令**
   - 根据需要点亮或关闭输入框旁的「薄弱点出题」开关，在聊天框输入出题要求并发送。可直接复用的指令示例：
     - `请覆盖全部模块出 10 道单选题和 2 道简答题，侧重核心原理与易混边界`
     - `帮我针对当前薄弱模块出 8 道题，题型包括单选、多选和填空`
     - `根据参考真题库的出题风格，围绕第 2 个模块命制 15 道模拟题`
3. **在刷题面板连续作答与复盘**
   - 待对话流中出现题集卡片且状态就绪后，点击卡片在右侧展开刷题面板（可随时切换全屏或收起）
   - 选定选项或填写答案后按 `Enter`（填空/简答为 `Ctrl+Enter`）或点击「提交并下一题」连续作答；选择题对错会即时显示，需要大模型判分的填空/简答及错题详细解析会在后台静默刷新完成
   - 点击顶部「错题本与正确率」查看薄弱模块并一键生成巩固题，或点击刷题面板右上角「导出 MD」保存试卷

---

## 数据存储与常见问题（FAQ）

### 本地数据保存在哪里？如何备份或清空？

- **对话、资料、题目与作答记录**：全部保存在本地 SQLite 数据库 `backend/data/doc2drill.db`（路径由 `config.yaml` 中 `database.sqlite_path` 指定）
- **本地导出的 Markdown 试卷**：保存在 `exports/` 目录（由 `config.yaml` 中 `export.local_dir` 指定）
- **备份与重置**：停止后端进程后直接复制 `backend/data/doc2drill.db` 即可完成全量备份；如需彻底清空重置，删除该 `.db` 文件并重启后端，系统会自动重建空库

### 常见问题排查

1. **提示未配置 API Key 或鉴权失败（401 / 422）**
   - 确认 `.env` 文件放在**项目根目录**（与 `config.yaml` 同级），而不是放在 `backend/` 下；确认 `LLM_API_KEY` 与 `LLM_BASE_URL` 末尾无多余空格或失效斜杠（通常需以 `/v1` 结尾），修改后在左下角「API 设置」弹窗点击「刷新状态」或重启后端
2. **模型接口限流（429）或超时（502）**
   - 批量出题与异步批改并发默认较高，若第三方接口频率受限，可在 `config.yaml` 中调低 `quiz_generation.max_concurrent_batches`（默认 `3`）与 `grading_worker.worker_concurrency`（默认 `3`），或增大 `llm.request_timeout_sec`（默认 `120.0`）
3. **前端启动后请求 `/api/...` 报错或连不上后端**
   - 确认终端 1 的后端已正常监听 `127.0.0.1:8000`（可访问 `http://127.0.0.1:8000/api/health` 返回 `{"status":"ok"}` 核实）；若更改了后端端口，需同步修改 `frontend/next.config.ts` 中的重写目标与环境变量 `DOC2DRILL_BACKEND_URL`
4. **Windows 下后端依赖安装失败或 RapidOCR 报错**
   - 请确保 Python 版本为 `>= 3.11`（64 位），优先使用 `uv sync` 基于 `backend/uv.lock` 还原锁定版本；若系统有多个 Python 环境，启动时使用 `uv run` 确保运行在 `backend/.venv` 中

---

## Roadmap

以下规划项当前**尚未实现**，仅作后续演进方向记录：

- [ ] 一键启动脚本与 Docker Compose 容器化部署
- [ ] 跨对话全局知识图谱与学习记忆打通（当前资料、题集与掌握度按单个对话隔离）
- [ ] 独立错题本的 PDF / Word 格式导出
- [ ] 多用户登录鉴权与云端数据同步
- [ ] 前端 ESLint v9 独立配置文件补齐

---

## 技术栈简览

- **后端**：Python 3.11+ · FastAPI · aiosqlite（SQLite）· OpenAI Python SDK · PyMuPDF / python-docx / python-pptx / RapidOCR
- **前端**：Next.js 15 · React 19 · TypeScript · Tailwind CSS · TanStack Query · Zustand
- **目录结构**：`backend/src/`（按 `conversations`、`documents`、`planning`、`chat`、`quiz`、`review`、`settings` 业务域组织）、`frontend/src/features/`（按功能模块组织）、`qa/`（混沌测试、语义评测与 Playwright 端到端回归集）

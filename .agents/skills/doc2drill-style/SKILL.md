---
name: doc2drill-style
description: Project code style profile for DOC2Drill (Python FastAPI backend + TypeScript/React frontend), following fastapi-best-practices and bulletproof-react. Use this before writing, editing, or reviewing any backend or frontend code in this project, even if the task does not explicitly mention coding style.
---

# DOC2Drill Code Style Profile

DOC2Drill 项目的唯一编码与架构规范，后端遵循 `fastapi-best-practices`（按业务域内聚），前端遵循 `bulletproof-react`（按 Feature 内聚），不混用其他项目的 Python 风格约定

格式化与静态检查由工具链强制保障：Python 侧使用 `ruff check`（规则 `E`、`F`、`I`）、`ruff format`（行宽 88）与 `mypy`；TypeScript 侧使用 `eslint` 与 `tsc --noEmit`

## 1. Naming Conventions

- **Python**：模块、函数、变量与目录统一使用 `snake_case`（禁止 `PascalCase.py` 模块命名）；Pydantic 模型、领域类与异常类使用 `PascalCase`；模块级常量使用 `UPPER_SNAKE_CASE`
- **TypeScript / React**：Hooks、Stores、API 客户端与工具模块使用 `kebab-case.ts`（如 `use-copy-feedback.ts`、`chat-stream-store.ts`）；React 组件使用 `PascalCase.tsx`；变量与函数使用 `camelCase`；接口与类型使用 `PascalCase`
- **Booleans**：状态与标志布尔值优先以 `is`、`has`、`loading` 或过去分词形容词开头（`isSending`、`hasHydrated`、`sourcesCollapsed`）

```python
ASK_MAX_TOKENS = 8192

class CreateConversationRequest(BaseModel):
    title: str | None = Field(None, description="Optional conversation title")
```

```typescript
interface WorkspaceLayoutState {
  sourcesCollapsed: boolean
  toggleSources: () => void
  setSources: (collapsed: boolean) => void
}
```

## 2. Domain & Feature Directory Structure

### Backend (`fastapi-best-practices`)

按业务域组织模块，避免按文件类型做全局水平切分，每个业务域自包含路由、契约与服务逻辑：

```text
backend/src/
├── core/           # config, database, exceptions, llm_client, tooling
├── conversations/  # router.py, schemas.py, service.py
├── documents/      # router.py, schemas.py, service.py, parsers.py, vision.py
├── planning/       # service.py, agent.py
├── chat/           # router.py, schemas.py, service.py, tools.py
├── quiz/           # router.py, schemas.py, service.py, generator.py, reviewer.py, grader.py, dedup.py
├── review/         # router.py, schemas.py, weakness.py, exporter.py
├── settings/       # router.py, schemas.py
└── main.py         # FastAPI app initialization, global exception handlers, router registration
```

- **极薄 Router**：`router.py` 只负责参数校验、依赖注入、调用 `service.py` 并返回 Pydantic 响应模型，不直接写 SQL 或多步骤业务编排
- **显式 Schema 分离**：在各域 `schemas.py` 中明确定义 `*Request` 与 `*Response`（Pydantic v2 `BaseModel`），并用 `Field(..., description=...)` 说明契约
- **单向依赖边界**：`core/` 不得反向依赖业务域；跨域协作通过目标域的 `service.py` 暴露的稳定函数或数据对象完成

### Frontend (`bulletproof-react`)

按功能特性（Feature Colocation）内聚代码，避免在顶层 `lib/` 或 `components/` 中平铺单一功能的 Hook、Store 与类型：

```text
frontend/src/
├── app/            # Next.js routes, providers, global layout
├── components/     # Truly cross-feature shared UI primitives
├── lib/            # Infrastructure singletons (apiClient, queryKeys, generic hooks like use-copy-feedback)
└── features/
    ├── workspace/  # components/, api/, hooks/, stores/, types/, index.ts
    ├── chat/       # components/, api/, hooks/, stores/, types/, index.ts
    ├── drill/      # components/, api/, hooks/, types/, index.ts
    ├── review/     # components/, api/, types/, index.ts
    └── settings/   # components/, api/, types/, index.ts
```

- **Public API（`index.ts`）**：每个 Feature 通过根目录 `index.ts` 导出对外组件、Hook 与类型；其他 Feature 或 `app/` 禁止跨目录直接导入 Feature 内部文件
- **单一 API 客户端 + TanStack Query**：所有 HTTP 请求复用全局唯一 `apiClient`，服务端状态统一封装为 TanStack Query Hooks，不把原始接口响应塞进全局客户端 Store
- **Zustand 仅管理客户端 UI 状态**：侧栏折叠、主题、流式临时 UI 状态保留在各自所属域的 Zustand Store 中，持久化 Store 必须提供唯一 `name`

## 3. Error Handling Philosophy

- **使用类型化领域异常**：统一继承项目根异常 `Doc2DrillError`（如 `NotFoundError`、`InvalidInputError`、`ConfigurationError`、`DatabaseOperationError`、`ExternalServiceError`、`RateLimitError`），由全局异常处理器映射为对应 HTTP 状态码，不在业务层直接抛裸 `HTTPException` 或 `ValueError`
- **Router 兜底不吞类型化异常**：路由层任何 `except Exception` 兜底前必须先原样 `raise` `HTTPException` 与 `Doc2DrillError`，避免把 4xx/422/429 误转成 500；500 响应仅返回脱敏提示并记录 `logger`
- **LLM 调用边界分类**：在模型调用边界捕获底层 SDK 异常，转换为可读的领域异常，并在解析结构化输出前清理推理/思考标签

```python
try:
    ...
except HTTPException:
    raise
except Doc2DrillError:
    raise
except Exception as exc:
    logger.exception(f"Unexpected error in quiz router: {exc}")
    raise HTTPException(status_code=500, detail="内部服务错误")
```

## 4. Async and Concurrency Discipline

- **全链路异步 I/O**：数据库查询（`aiosqlite`）、外部 HTTP 请求与 LLM 调用一律使用 `async`/`await`，禁止在事件循环中直接执行同步阻塞 I/O
- **后台长任务即发即忘**：文档解析规划、批量出题与异步批改由服务层函数校验前置条件并提交后台任务后立即返回状态或 ID，任务内部自行持久化进度
- **React 异步竞态防护**：乐观更新或流式输出进行中时，使用 `useRef` 标志位阻止后台 refetch 触发的 `useEffect` 用旧数据覆盖本地态

## 5. Type Usage

- **Python 3.11+ 原生类型注解**：优先使用内置泛型（`list[str]`、`dict[str, Any]`、`T | None`），所有公开函数、服务接口与 Router 参数/返回值均需完整标注类型
- **Pydantic v2 建模**：有限枚举值使用 `Literal[...]`，可变默认值使用 `Field(default_factory=...)`，避免在核心业务契约中使用无结构的 `dict[str, Any]` 透传
- **TypeScript 严格边界**：禁止使用 `any`；捕获异常一律标注为 `unknown` 并显式收窄后再读取信息

```python
class QuestionItem(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    question_text: str
    question_type: Literal["single_choice", "multiple_choice", "fill_blank", "short_answer"]
    options: list[str] | None = None
    correct_answer: str
    explanation: str | None = None
```

## 6. Comments and Documentation

- **解释 Why 而非 What**：自解释的变量与函数不加废话注释；非显而易见的并发约束、Token 预算、状态机边界或外部兼容逻辑必须写清原因
- **简洁 Docstring**：Router 端点、Service 公开函数与异常类保留一行简洁的 docstring

```python
# Output budget shared across Ask stages so reasoning models retain enough
# tokens for the visible answer after thinking.
ASK_MAX_TOKENS = 8192
```

## 7. What NOT to Default To

- **不要把路由、模型、SQL 与 LLM 调用堆进单一文件**——按业务域拆分 `router.py`、`schemas.py`、`service.py`
- **不要跨 Feature 深层导入内部实现**——始终通过 `features/<name>/index.ts` 暴露与消费公共接口
- **不要新建多套 `axios` 实例或零散 `fetch` 封装**——统一通过全局 `apiClient` 与 TanStack Query Hook 访问接口
- **不要在未重新抛出 `Doc2DrillError` 的情况下捕获 `Exception`**——防止业务错误被静默吞掉或变成 500
- **不要在任何日志、异常或接口响应中输出 API Key**

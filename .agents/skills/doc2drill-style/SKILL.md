---
name: doc2drill-style
description: Project code style profile for DOC2Drill (Python FastAPI backend + TypeScript/React frontend). Use this before writing, editing, or reviewing any backend or frontend code in this project, even if the task does not explicitly mention coding style.
---

# DOC2Drill Code Style Profile

Code style profile for DOC2Drill's Python (FastAPI + Pydantic v2 + SQLite) backend and TypeScript (React / Next.js + TanStack Query + Zustand) frontend, derived from `open-notebook` and `ExamGenerator`

Formatting and basic linting are enforced by tooling rather than manual rules: `ruff check` (rules `E`, `F`, `I`), `ruff format` (line length 88), `mypy` on Python; `eslint` and `tsc` on TypeScript

## 1. Naming Conventions

- **Python**: `snake_case` for modules, functions, and variables; `PascalCase` for Pydantic models, domain classes, and exceptions; `UPPER_SNAKE_CASE` for module constants
- **TypeScript / React**: `kebab-case.ts` for hooks, stores, and API clients (`use-notebook-chat.ts`, `notebook-columns-store.ts`); `PascalCase.tsx` for React components; `camelCase` for variables and functions; `PascalCase` for interfaces and types
- **Booleans**: prefix state and flag booleans with `is`, `has`, `loading`, or descriptive past-participle adjectives (`isSending`, `hasHydrated`, `sourcesCollapsed`, `archived`)

```python
ASK_MAX_TOKENS = 8192

class CreateSessionRequest(BaseModel):
    notebook_id: str = Field(..., description="Notebook ID to create session for")
    title: Optional[str] = Field(None, description="Optional session title")
```

```typescript
interface NotebookColumnsState {
  sourcesCollapsed: boolean
  notesCollapsed: boolean
  toggleSources: () => void
  setSources: (collapsed: boolean) => void
}
```

## 2. Module, Router, and Component Structure

- **Thin FastAPI routers**: keep route handlers in `api/routers/*.py` focused on request validation, calling domain/service functions, and returning Pydantic response models; extract shared or multi-step orchestration (such as background job submission) into `api/*_service.py`
- **Dedicated request/response schemas**: define explicit `*Request` and `*Response` Pydantic v2 `BaseModel` classes at the top of each router or in `api/models.py`, with `Field(..., description=...)`
- **Single API client + TanStack Query hooks**: route all HTTP calls through one shared `apiClient` (`axios` instance with interceptors), and wrap every server query/mutation in custom hooks under `src/lib/hooks/` using centralized `QUERY_KEYS`
- **Zustand for persisted UI layout state**: keep sidebar, column collapse, and theme state in small Zustand `persist` stores under `src/lib/stores/`, each with a unique storage `name`

```python
@router.get("/chat/sessions", response_model=List[ChatSessionResponse])
async def get_sessions(notebook_id: str = Query(..., description="Notebook ID")):
    """Get all chat sessions for a notebook."""
    ...
```

```typescript
export function useCreateNotebook() {
  const queryClient = useQueryClient()
  const { toast } = useToast()
  const { t } = useTranslation()

  return useMutation({
    mutationFn: (data: CreateNotebookRequest) => notebooksApi.create(data),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: QUERY_KEYS.notebooks })
      toast({
        title: t('common.success'),
        description: t('notebooks.createSuccess'),
      })
    },
    onError: (error: unknown) => {
      toast({
        title: t('common.error'),
        description: t(getApiErrorKey(error, t('common.error'))),
        variant: 'destructive',
      })
    },
  })
}
```

## 3. Error Handling Philosophy

- **Typed domain exceptions over bare `HTTPException` or `ValueError`**: define a base project exception (e.g., `Doc2DrillError`) and specific subclasses (`NotFoundError`, `InvalidInputError`, `ConfigurationError`, `DatabaseOperationError`, `ExternalServiceError`, `RateLimitError`), mapped to HTTP status codes by global handlers
- **Preserve typed errors in router catch-alls**: re-raise `HTTPException` and domain errors before any `except Exception` fallback so typed errors reach the global handler with their real status code; sanitize unexpected 500 responses and log with `logger`
- **Wrap LLM calls with error classification**: catch provider exceptions at the AI boundary, classify them into user-readable typed exceptions, and strip reasoning/thinking tags before parsing structured output

```python
try:
    ...
except HTTPException:
    raise
except Doc2DrillError:
    raise
except Exception as e:
    logger.error(f"Error fetching chat sessions: {str(e)}")
    raise HTTPException(
        status_code=500, detail=f"Error fetching chat sessions: {str(e)}"
    )
```

```python
try:
    ai_message = await model.ainvoke(system_prompt)
    cleaned_content = clean_thinking_content(extract_text_content(ai_message.content))
    result = parser.parse(cleaned_content)
except Doc2DrillError:
    raise
except Exception as e:
    error_class, user_message = classify_error(e)
    raise error_class(user_message) from e
```

## 4. Async and Concurrency Discipline

- **Async-first I/O**: every database query, outgoing HTTP call (`httpx.AsyncClient`), and LLM invocation is `async` and `await`-ed; never run blocking I/O directly on the event loop
- **Fire-and-forget background jobs**: submit long-running tasks (document ingestion, batch question generation, async grading) via a service method that returns a job ID immediately, while workers update persisted state
- **Ref guards for async React effects**: when an in-flight request or optimistic UI update can race with a background refetch, guard `useEffect` state syncs with a `useRef` flag rather than letting stale refetches overwrite optimistic messages

```typescript
// Skip effect sync while a send is in flight so a stale refetch
// does not hide the optimistic user message until the reply arrives.
useEffect(() => {
  if (preserveMessagesAfterSendRef.current && !sendingRef.current) {
    preserveMessagesAfterSendRef.current = false
    return
  }
  if (currentSession?.messages && !sendingRef.current) {
    setMessages(currentSession.messages)
  }
}, [currentSession, isSending])
```

## 5. Comments and Documentation

- **Explain why, not what**: skip comments where symbol names are self-explanatory; use inline comments to document non-obvious constraints, race conditions, token limits, or workarounds
- **Concise docstrings**: add short one-line docstrings on router endpoints, service methods, and exception classes

```python
# Output budget shared by the three Ask stages. The previous 2000 cap
# silently truncated answers in token-dense languages and left reasoning
# models with no budget for the visible answer after their thinking.
ASK_MAX_TOKENS = 8192
```

## 6. Type Usage

- **Explicit Python signatures and Pydantic v2**: type-annotate all function parameters and return values; use `Literal[...]` for finite domains such as question types and difficulty levels, and `Field(default_factory=...)` for mutable defaults
- **Strict TypeScript boundaries**: define interfaces for hook parameters, store states, and API DTOs; type caught errors as `unknown` and narrow explicitly instead of using `any`

```python
class Question(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    question_text: str
    question_type: Literal["single_choice", "multiple_choice", "fill_blank", "short_answer"]
    options: Optional[List[str]] = None
    correct_answer: str
    explanation: Optional[str] = None
```

## 7. Directory Organization

- **Layer-separated backend**:
  - `api/routers/` — HTTP endpoints and request/response schemas
  - `api/*_service.py` — multi-step orchestration and background job submission
  - Core domain / AI / database modules separated from HTTP transport
- **Feature-grouped frontend (`src/`)**:
  - `lib/api/` — `apiClient` and per-resource API wrappers
  - `lib/hooks/` — TanStack Query hooks and stateful chat/drill hooks
  - `lib/stores/` — Zustand client UI stores
  - `lib/types/` — shared TypeScript API/domain interfaces
  - `components/` — UI primitives and feature components

## 8. What NOT to Default To

- **Do not put routes, models, DB queries, and LLM calls into one monolithic `server.py`** — split routers, schemas, domain models, and AI pipelines from the start
- **Do not raise bare `HTTPException` or `ValueError` for domain errors** — raise typed domain exceptions and let global handlers map them to HTTP status codes
- **Do not create multiple `axios` instances or `fetch` wrappers** — use the single `apiClient` and wrap calls in TanStack Query hooks
- **Do not catch `Exception` before re-raising `HTTPException` and domain errors** — swallowing typed exceptions turns 4xx/422/429 responses into 500s
- **Do not log or return API key values** in any endpoint response or log line

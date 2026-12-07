"""Conversation-scoped read/action tools for the main chat agent."""

import json
import uuid
from dataclasses import dataclass
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from api.models import QuizSetSummaryResponse
from api.planning_service import spawn_planning
from api.quiz_service import create_batches_for_plan, spawn_quiz_generation
from doc2drill.agents.planner import ModuleAllocation, QuizDispatchPlan
from doc2drill.config import get_project_config
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.dedup import retrieve_top_chunks
from doc2drill.parsers import extract_image_ids_from_text
from doc2drill.tooling import ToolRegistry, ToolSpec
from doc2drill.vision import enrich_text_with_vision_descriptions
from doc2drill.weakness import build_weakness_profile


@dataclass
class ChatToolContext:
    """Per-turn mutable state shared across tool invocations."""

    conversation_id: str
    planning_status: str
    created_quiz_set: Optional[QuizSetSummaryResponse] = None
    dispatched_quiz_count: int = 0
    mutated_planning: bool = False
    mutated_documents: bool = False


class SearchStudyMaterialsArgs(BaseModel):
    """Arguments for retrieving study material chunks on demand."""

    query: str = Field(
        "",
        description="检索关键词或问题，留空时按顺序读取指定模块或文件的前几个切片",
    )
    module_id: Optional[str] = Field(None, description="限定检索的知识模块 ID")
    filename: Optional[str] = Field(
        None, description="限定检索的文件名（支持子串匹配）"
    )
    top_k: int = Field(6, ge=1, le=12, description="返回切片数量上限")
    include_vision: bool = Field(
        True, description="命中切片含图片占位符时是否加载视觉精解"
    )


class GetWeaknessArgs(BaseModel):
    """Arguments for inspecting module mastery and wrong-question details."""

    module_id: Optional[str] = Field(None, description="按知识模块 ID 过滤")
    question_type: Optional[
        Literal["single_choice", "multiple_choice", "fill_blank", "short_answer"]
    ] = Field(None, description="按题型过滤")
    include_wrong_details: bool = Field(True, description="是否返回具体错题明细")
    limit: int = Field(10, ge=1, le=20, description="返回错题条数上限")


class GetQuizSetDetailArgs(BaseModel):
    """Arguments for listing quiz sets or reading a specific quiz set."""

    quiz_set_id: Optional[str] = Field(
        None, description="留空返回全部题集摘要；填入 ID 返回该题集题目与作答明细"
    )
    only_wrong_or_failed: bool = Field(
        False, description="仅筛选错题、半对题或批改失败题"
    )
    limit: int = Field(30, ge=1, le=50, description="返回题目数量上限")


class ReplanModulesArgs(BaseModel):
    """Arguments for triggering module replanning with custom instructions."""

    custom_instruction: str = Field(
        ...,
        min_length=1,
        description="用户对模块拆分、合并、重命名或范围调整的具体要求",
    )
    bypass_cache: bool = Field(
        True, description="是否绕过 module_plan 缓存重新规划"
    )


class DispatchQuizArgs(BaseModel):
    """Arguments for dispatching a quiz generation blueprint to Agent 2."""

    title: str = Field(..., min_length=1, description="题集标题")
    style_notes: str = Field("", description="全局难度、场景或出题风格要求")
    adaptive_mode: bool = Field(
        False, description="是否为薄弱点/错题自适应强化模式"
    )
    allocations: list[ModuleAllocation] = Field(
        ..., min_length=1, description="各知识模块题型数量与侧重点分配"
    )


class DeleteDocumentsArgs(BaseModel):
    """Arguments for deleting uploaded documents in the conversation."""

    doc_ids: list[str] = Field(..., min_length=1, description="需要删除的资料 ID 列表")


async def _handle_search_study_materials(
    args: SearchStudyMaterialsArgs, ctx: ChatToolContext
) -> dict[str, Any]:
    async with get_connection() as conn:
        allowed_cids: Optional[set[str]] = None
        if args.module_id:
            mod_row = await (
                await conn.execute(
                    "SELECT source_chunk_ids FROM knowledge_modules WHERE id = ? AND conversation_id = ?",
                    (args.module_id, ctx.conversation_id),
                )
            ).fetchone()
            if not mod_row:
                return {"ok": False, "error": f"未找到模块 ID: {args.module_id}"}
            try:
                allowed_cids = {
                    str(x)
                    for x in json.loads(str(mod_row["source_chunk_ids"] or "[]"))
                }
            except json.JSONDecodeError:
                allowed_cids = set()

        cur = await conn.execute(
            """
            SELECT c.id, c.heading_path, c.content_text, c.char_count, d.filename
            FROM document_chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE c.conversation_id = ? AND d.doc_role = 'study_material'
            ORDER BY d.created_at ASC, c.chunk_index ASC
            """,
            (ctx.conversation_id,),
        )
        candidates = [dict(r) for r in await cur.fetchall()]

    if allowed_cids is not None:
        candidates = [c for c in candidates if str(c["id"]) in allowed_cids]
    if args.filename and args.filename.strip():
        needle = args.filename.strip().lower()
        candidates = [
            c for c in candidates if needle in str(c.get("filename") or "").lower()
        ]

    if not candidates:
        return {"ok": True, "total_candidates": 0, "chunks": []}

    query_text = args.query.strip()
    selected = (
        retrieve_top_chunks(query_text, candidates, top_k=args.top_k)
        if query_text
        else candidates[: args.top_k]
    )

    chunks_out: list[dict[str, Any]] = []
    for ch in selected:
        content = str(ch.get("content_text") or "")[:1800]
        if args.include_vision and extract_image_ids_from_text(content):
            content = await enrich_text_with_vision_descriptions(
                ctx.conversation_id, content
            )
        chunks_out.append(
            {
                "chunk_id": str(ch["id"]),
                "filename": str(ch.get("filename") or ""),
                "heading_path": str(ch.get("heading_path") or "正文"),
                "char_count": int(ch.get("char_count") or len(content)),
                "content": content,
            }
        )
    return {
        "ok": True,
        "total_candidates": len(candidates),
        "chunks": chunks_out,
    }


async def _handle_get_weakness(
    args: GetWeaknessArgs, ctx: ChatToolContext
) -> dict[str, Any]:
    profile = await build_weakness_profile(ctx.conversation_id)
    modules = profile.get("modules") or []
    if args.module_id:
        modules = [m for m in modules if m.get("module_id") == args.module_id]

    wrong_items: list[dict[str, Any]] = []
    if args.include_wrong_details:
        clauses = [
            "qs.conversation_id = ?",
            "a.verdict IN ('incorrect', 'partial')",
        ]
        params: list[Any] = [ctx.conversation_id]
        if args.module_id:
            clauses.append("q.module_id = ?")
            params.append(args.module_id)
        if args.question_type:
            clauses.append("q.question_type = ?")
            params.append(args.question_type)
        params.append(args.limit)

        async with get_connection() as conn:
            cur = await conn.execute(
                f"""
                SELECT q.id AS question_id, q.quiz_set_id, q.module_id, q.module_title,
                       q.question_type, q.stem, q.correct_answer, q.source_chunk_ids,
                       a.user_answer, a.verdict, a.score, a.missed_points, a.explanation
                FROM questions q
                JOIN quiz_sets qs ON qs.id = q.quiz_set_id
                JOIN question_attempts a ON a.question_id = q.id
                WHERE {' AND '.join(clauses)}
                ORDER BY COALESCE(a.graded_at, a.submitted_at) DESC
                LIMIT ?
                """,
                params,
            )
            rows = [dict(r) for r in await cur.fetchall()]

        for r in rows:
            wrong_items.append(
                {
                    "question_id": str(r["question_id"]),
                    "quiz_set_id": str(r["quiz_set_id"]),
                    "module_id": r.get("module_id"),
                    "module_title": str(r.get("module_title") or ""),
                    "question_type": str(r.get("question_type") or ""),
                    "stem": str(r.get("stem") or "")[:200],
                    "user_answer": str(r.get("user_answer") or "")[:120],
                    "correct_answer": str(r.get("correct_answer") or "")[:120],
                    "verdict": str(r.get("verdict") or ""),
                    "score": r.get("score"),
                    "missed_points": json.loads(r["missed_points"])
                    if r.get("missed_points")
                    else [],
                    "explanation": str(r.get("explanation") or "")[:180],
                    "source_chunk_ids": json.loads(r["source_chunk_ids"])
                    if r.get("source_chunk_ids")
                    else [],
                }
            )

    return {
        "ok": True,
        "total_answered": profile.get("total_answered", 0),
        "modules": modules,
        "wrong_questions": wrong_items,
    }


async def _handle_get_quiz_set_detail(
    args: GetQuizSetDetailArgs, ctx: ChatToolContext
) -> dict[str, Any]:
    async with get_connection() as conn:
        if not args.quiz_set_id:
            cur = await conn.execute(
                """
                SELECT id, title, total_count, completed_batches, total_batches,
                       status, error_message, created_at
                FROM quiz_sets
                WHERE conversation_id = ?
                ORDER BY created_at DESC
                LIMIT 15
                """,
                (ctx.conversation_id,),
            )
            return {
                "ok": True,
                "quiz_sets": [dict(r) for r in await cur.fetchall()],
            }

        qs_row = await (
            await conn.execute(
                """
                SELECT id, title, total_count, completed_batches, total_batches,
                       status, error_message, style_notes, is_adaptive, created_at
                FROM quiz_sets
                WHERE id = ? AND conversation_id = ?
                """,
                (args.quiz_set_id, ctx.conversation_id),
            )
        ).fetchone()
        if not qs_row:
            return {"ok": False, "error": f"未找到题集 ID: {args.quiz_set_id}"}

        filter_sql = (
            "AND (a.verdict IN ('incorrect', 'partial') OR a.grading_status = 'failed')"
            if args.only_wrong_or_failed
            else ""
        )
        q_cur = await conn.execute(
            f"""
            SELECT q.id AS question_id, q.sort_order, q.module_id, q.module_title,
                   q.question_type, q.stem, a.grading_status, a.verdict, a.score,
                   a.user_answer, a.error_message
            FROM questions q
            LEFT JOIN question_attempts a ON a.question_id = q.id
            WHERE q.quiz_set_id = ? {filter_sql}
            ORDER BY q.sort_order ASC
            LIMIT ?
            """,
            (args.quiz_set_id, args.limit),
        )
        q_rows = [dict(r) for r in await q_cur.fetchall()]

    questions_out = [
        {
            "number": int(r["sort_order"]) + 1,
            "question_id": str(r["question_id"]),
            "module_title": str(r.get("module_title") or ""),
            "question_type": str(r.get("question_type") or ""),
            "stem": str(r.get("stem") or "")[:120],
            "grading_status": str(r.get("grading_status") or "unanswered"),
            "verdict": r.get("verdict"),
            "score": r.get("score"),
            "user_answer": str(r.get("user_answer") or "")[:120],
            "error_message": r.get("error_message"),
        }
        for r in q_rows
    ]
    return {
        "ok": True,
        "quiz_set": dict(qs_row),
        "questions": questions_out,
    }


async def _handle_replan_modules(
    args: ReplanModulesArgs, ctx: ChatToolContext
) -> dict[str, Any]:
    if ctx.planning_status == "planning" or ctx.mutated_planning:
        return {
            "ok": False,
            "error": "当前已有知识模块规划任务在后台运行，请等待完成后再调整",
        }

    async with get_connection() as conn:
        doc_row = await (
            await conn.execute(
                "SELECT 1 FROM documents WHERE conversation_id = ? AND doc_role = 'study_material' LIMIT 1",
                (ctx.conversation_id,),
            )
        ).fetchone()
    if not doc_row:
        return {"ok": False, "error": "当前对话尚无学习资料，请先上传资料"}

    version = await spawn_planning(
        ctx.conversation_id,
        plan_study=True,
        plan_ref=False,
        use_module_cache=not args.bypass_cache,
        custom_instruction=args.custom_instruction.strip(),
    )
    ctx.mutated_planning = True
    ctx.planning_status = "planning"
    return {
        "ok": True,
        "status": "planning",
        "planning_version": version,
    }


async def _handle_dispatch_quiz(
    args: DispatchQuizArgs, ctx: ChatToolContext
) -> dict[str, Any]:
    if ctx.planning_status == "planning":
        return {
            "ok": False,
            "error": "当前资料的知识模块正在后台规划整理中，请等待规划完成后再发起出题",
        }
    if ctx.dispatched_quiz_count >= 1:
        return {
            "ok": False,
            "error": "本轮对话已派发一套练习题，请勿在单次回复中重复创建多套题集",
        }

    try:
        plan = QuizDispatchPlan(
            title=args.title.strip(),
            style_notes=args.style_notes.strip(),
            adaptive_mode=args.adaptive_mode,
            allocations=args.allocations,
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    async with get_connection() as conn:
        mod_cur = await conn.execute(
            "SELECT id, title FROM knowledge_modules WHERE conversation_id = ? ORDER BY sort_order ASC",
            (ctx.conversation_id,),
        )
        real_mods = [dict(r) for r in await mod_cur.fetchall()]

    if not real_mods:
        return {
            "ok": False,
            "error": "当前对话尚无可用的知识模块，请先上传学习资料并完成模块规划",
        }

    valid_mod_ids = {str(m["id"]) for m in real_mods}
    invalid_ids = [
        alloc.module_id
        for alloc in plan.allocations
        if alloc.module_id not in valid_mod_ids
    ]
    if invalid_ids:
        return {
            "ok": False,
            "error": (
                f"allocations 包含无效的 module_id: {invalid_ids}。"
                f"可用模块列表: {real_mods}"
            ),
        }

    cfg = get_project_config().quiz_generation
    total_count = sum(a.total for a in plan.allocations)
    if total_count < cfg.min_questions or total_count > cfg.max_questions:
        return {
            "ok": False,
            "error": f"总题量必须在 {cfg.min_questions}~{cfg.max_questions} 之间",
        }

    quiz_set_id = str(uuid.uuid4())
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute(
            """
            INSERT INTO quiz_sets
            (id, conversation_id, title, total_count, completed_batches, total_batches,
             style_notes, is_adaptive, status, created_at)
            VALUES (?, ?, ?, ?, 0, 0, ?, ?, 'generating', ?)
            """,
            (
                quiz_set_id,
                ctx.conversation_id,
                plan.title,
                total_count,
                plan.style_notes,
                1 if plan.adaptive_mode else 0,
                now,
            ),
        )
        await conn.commit()

    total_batches = await create_batches_for_plan(quiz_set_id, plan)
    spawn_quiz_generation(quiz_set_id, ctx.conversation_id, plan)

    ctx.created_quiz_set = QuizSetSummaryResponse(
        id=quiz_set_id,
        conversation_id=ctx.conversation_id,
        title=plan.title,
        total_count=total_count,
        completed_batches=0,
        total_batches=total_batches,
        status="generating",
        error_message=None,
        created_at=now,
    )
    ctx.dispatched_quiz_count += 1
    return {
        "ok": True,
        "quiz_set_id": quiz_set_id,
        "title": plan.title,
        "total_count": total_count,
        "total_batches": total_batches,
        "adaptive_mode": plan.adaptive_mode,
    }


async def _handle_delete_documents(
    args: DeleteDocumentsArgs, ctx: ChatToolContext
) -> dict[str, Any]:
    async with get_connection() as conn:
        placeholders = ",".join("?" for _ in args.doc_ids)
        cur = await conn.execute(
            f"""
            SELECT id, filename, doc_role FROM documents
            WHERE conversation_id = ? AND id IN ({placeholders})
            """,
            (ctx.conversation_id, *args.doc_ids),
        )
        matched = [dict(r) for r in await cur.fetchall()]
        if not matched:
            return {"ok": False, "error": "未找到匹配的文档 ID"}

        matched_ids = [str(r["id"]) for r in matched]
        del_placeholders = ",".join("?" for _ in matched_ids)
        await conn.execute(
            f"DELETE FROM documents WHERE conversation_id = ? AND id IN ({del_placeholders})",
            (ctx.conversation_id, *matched_ids),
        )
        await conn.commit()

    deleted_roles = {str(r["doc_role"]) for r in matched}
    await spawn_planning(
        ctx.conversation_id,
        plan_study=("study_material" in deleted_roles),
        plan_ref=("reference_bank" in deleted_roles),
    )
    ctx.mutated_documents = True
    ctx.planning_status = "planning"
    return {
        "ok": True,
        "deleted": [
            {"id": str(r["id"]), "filename": str(r["filename"]), "doc_role": str(r["doc_role"])}
            for r in matched
        ],
    }


def build_chat_tool_registry() -> ToolRegistry:
    """Create the 6-tool registry for the main conversational Agent."""
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="search_study_materials",
            description="按关键词、模块 ID 或文件名检索当前对话学习资料的切片原文（含关联图片视觉精解）。",
            args_model=SearchStudyMaterialsArgs,
            handler=_handle_search_study_materials,
            is_mutating=False,
        )
    )
    registry.register(
        ToolSpec(
            name="get_weakness_and_wrong_questions",
            description="查询各知识模块掌握度、推荐权重、高频遗漏点，以及具体错题/半对题明细与所属切片。",
            args_model=GetWeaknessArgs,
            handler=_handle_get_weakness,
            is_mutating=False,
        )
    )
    registry.register(
        ToolSpec(
            name="get_quiz_set_detail",
            description="查询历史题集摘要列表，或查看指定题集的逐题作答情况与 Agent 3 判分结果。",
            args_model=GetQuizSetDetailArgs,
            handler=_handle_get_quiz_set_detail,
            is_mutating=False,
        )
    )
    registry.register(
        ToolSpec(
            name="replan_modules",
            description="驱动规划子智能体按用户要求合并、拆分、重命名或调整知识模块划分。",
            args_model=ReplanModulesArgs,
            handler=_handle_replan_modules,
            is_mutating=True,
        )
    )
    registry.register(
        ToolSpec(
            name="dispatch_quiz_generation",
            description="派发模块题量分配蓝图给 Agent 2 出题与 Reviewer 质检子智能体，支持常规出题与薄弱点自适应变式出题。",
            args_model=DispatchQuizArgs,
            handler=_handle_dispatch_quiz,
            is_mutating=True,
        )
    )
    registry.register(
        ToolSpec(
            name="delete_documents",
            description="删除当前对话中指定的已上传学习资料或参考题库文件，并自动触发模块重规划。",
            args_model=DeleteDocumentsArgs,
            handler=_handle_delete_documents,
            is_mutating=True,
        )
    )
    return registry


_TOOL_LABELS: dict[str, str] = {
    "search_study_materials": "检索学习资料",
    "get_weakness_and_wrong_questions": "查询薄弱点与错题",
    "get_quiz_set_detail": "查阅历史试卷",
    "replan_modules": "调度规划子 Agent",
    "dispatch_quiz_generation": "派发出题子 Agent",
    "delete_documents": "删除资料并重规划",
}


def describe_tool_start(tool_name: str, raw_arguments: str) -> tuple[str, str]:
    """Return user-friendly Chinese (label, detail) for a tool invocation."""
    label = _TOOL_LABELS.get(tool_name, tool_name)
    try:
        args = json.loads(raw_arguments or "{}")
    except json.JSONDecodeError:
        args = {}
    if not isinstance(args, dict):
        args = {}

    if tool_name == "search_study_materials":
        query = str(args.get("query") or "").strip()
        filename = str(args.get("filename") or "").strip()
        if query:
            return label, f"关键词：{query[:40]}"
        if filename:
            return label, f"文件：{filename[:40]}"
        return label, "按模块顺序读取资料切片"
    if tool_name == "get_weakness_and_wrong_questions":
        return label, "汇总模块掌握度与近期错题"
    if tool_name == "get_quiz_set_detail":
        if args.get("quiz_set_id"):
            return label, "查看指定题集作答明细"
        return label, "获取历史题集目录"
    if tool_name == "replan_modules":
        inst = str(args.get("custom_instruction") or "").strip()
        return label, inst[:45] or "按新要求调整模块划分"
    if tool_name == "dispatch_quiz_generation":
        title = str(args.get("title") or "练习题集").strip()
        allocs = args.get("allocations") or []
        total = 0
        if isinstance(allocs, list):
            for a in allocs:
                if isinstance(a, dict):
                    total += sum(
                        int(a.get(k) or 0)
                        for k in (
                            "single_choice",
                            "multiple_choice",
                            "fill_blank",
                            "short_answer",
                        )
                    )
        return label, f"{title[:30]}（共 {total} 题）" if total > 0 else title[:40]
    if tool_name == "delete_documents":
        doc_ids = args.get("doc_ids") or []
        cnt = len(doc_ids) if isinstance(doc_ids, list) else 0
        return label, f"删除 {cnt} 份资料"
    return label, ""


def describe_tool_end(tool_name: str, raw_output: str, ok: bool) -> str:
    """Return a concise user-facing summary of a completed tool call."""
    try:
        data = json.loads(raw_output or "{}")
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}

    if not ok or data.get("ok") is False:
        err = str(data.get("error") or "执行失败").strip()
        return err[:60]

    if tool_name == "search_study_materials":
        chunks = data.get("chunks") or []
        return f"命中 {len(chunks)} 个切片"
    if tool_name == "get_weakness_and_wrong_questions":
        answered = int(data.get("total_answered") or 0)
        wrongs = data.get("wrong_questions") or []
        return f"已答 {answered} 题，命中 {len(wrongs)} 道错题"
    if tool_name == "get_quiz_set_detail":
        if "quiz_sets" in data:
            return f"共 {len(data.get('quiz_sets') or [])} 套题集"
        return f"返回 {len(data.get('questions') or [])} 道题目"
    if tool_name == "replan_modules":
        return "已提交后台重规划"
    if tool_name == "dispatch_quiz_generation":
        batches = int(data.get("total_batches") or 0)
        return f"已拆分为 {batches} 个批次生成"
    if tool_name == "delete_documents":
        deleted = data.get("deleted") or []
        return f"已删除 {len(deleted)} 份并触发重规划"
    return "已完成"

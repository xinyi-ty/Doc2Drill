"""Agent 1: Knowledge module planning, document-grounded Q&A, and task routing."""

import json
import uuid
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, model_validator

from doc2drill.database import get_connection, utc_now_iso
from doc2drill.llm_client import call_llm_structured


class PlannedModule(BaseModel):
    """Single knowledge module planned by Agent 1."""

    title: str = Field(..., min_length=1, description="模块名称")
    summary: str = Field(..., min_length=1, description="模块涵盖的核心知识点摘要")
    source_doc_ids: list[str] = Field(
        default_factory=list, description="关联的资料 ID 列表"
    )


class ModulePlanOutput(BaseModel):
    """Structured module partitioning output."""

    modules: list[PlannedModule] = Field(..., min_length=1, max_length=5)


class ModuleAllocation(BaseModel):
    """Per-module question count allocation for Agent 2."""

    module_id: str = Field(..., description="知识模块 ID")
    module_title: str = Field(..., description="知识模块名称")
    single_choice: int = Field(0, ge=0, le=20)
    multiple_choice: int = Field(0, ge=0, le=20)
    fill_blank: int = Field(0, ge=0, le=20)
    short_answer: int = Field(0, ge=0, le=20)
    focus: str = Field("", description="本模块出题侧重点")

    @property
    def total(self) -> int:
        """Total questions allocated to this module."""
        return (
            self.single_choice
            + self.multiple_choice
            + self.fill_blank
            + self.short_answer
        )


class QuizDispatchPlan(BaseModel):
    """Global quiz blueprint produced by Agent 1 for Agent 2."""

    title: str = Field(..., min_length=1, description="题集标题")
    style_notes: str = Field("", description="用户指定的难度或出题风格要求")
    allocations: list[ModuleAllocation] = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_total_questions(self) -> "QuizDispatchPlan":
        """Ensure total allocated questions fall within Part A bounds (1..20)."""
        total = sum(item.total for item in self.allocations)
        if total < 1 or total > 20:
            raise ValueError(f"Part A 单次总题量必须在 1~20 之间，当前为 {total}")
        return self


class ChatRouteDecision(BaseModel):
    """Structured routing decision for a user message in the conversation."""

    intent: Literal["qa", "delete_document", "generate_quiz"]
    reply: str = Field(..., min_length=1, description="返回给用户的对话回复文本")
    target_doc_ids: list[str] = Field(
        default_factory=list,
        description="当 intent 为 delete_document 时需要删除的资料 ID 列表",
    )
    quiz_plan: Optional[QuizDispatchPlan] = Field(
        None,
        description="当 intent 为 generate_quiz 时的模块题量分配蓝图",
    )

    @model_validator(mode="after")
    def validate_intent_payload(self) -> "ChatRouteDecision":
        """Ensure required payload fields exist for delete and quiz intents."""
        if self.intent == "delete_document" and not self.target_doc_ids:
            raise ValueError("intent 为 delete_document 时必须提供 target_doc_ids")
        if self.intent == "generate_quiz" and self.quiz_plan is None:
            raise ValueError("intent 为 generate_quiz 时必须提供 quiz_plan")
        return self


async def replan_modules(conversation_id: str) -> list[dict[str, Any]]:
    """Re-partition all active documents in a conversation into 2-5 knowledge modules."""
    async with get_connection() as conn:
        cursor = await conn.execute(
            """
            SELECT id, filename, content_text, char_count
            FROM documents
            WHERE conversation_id = ?
            ORDER BY created_at ASC
            """,
            (conversation_id,),
        )
        docs = [dict(row) for row in await cursor.fetchall()]

        if not docs:
            await conn.execute(
                "DELETE FROM knowledge_modules WHERE conversation_id = ?",
                (conversation_id,),
            )
            await conn.commit()
            return []

    doc_blocks = []
    valid_doc_ids = {d["id"] for d in docs}
    for doc in docs:
        doc_blocks.append(
            f"【资料 ID: {doc['id']} | 文件名: {doc['filename']} | 字数: {doc['char_count']}】\n"
            f"{doc['content_text']}"
        )
    combined_docs = "\n\n---\n\n".join(doc_blocks)

    system_prompt = (
        "你是 DOC2Drill 的主控规划器（Agent 1）。请阅读当前对话下的全部学习资料，"
        "将其合理划分为 2~5 个相对独立的知识模块（若资料内容极少可划分为 1~2 个模块）。"
        "每个模块需给出简洁标题、核心知识点摘要，以及关联的资料 ID 列表。"
    )
    user_prompt = f"以下是当前对话的全部学习资料：\n\n{combined_docs}"

    plan = await call_llm_structured(
        system_prompt, user_prompt, ModulePlanOutput, role="agent1"
    )

    now = utc_now_iso()
    saved_modules: list[dict[str, Any]] = []
    async with get_connection() as conn:
        await conn.execute(
            "DELETE FROM knowledge_modules WHERE conversation_id = ?",
            (conversation_id,),
        )
        for idx, mod in enumerate(plan.modules):
            mod_id = str(uuid.uuid4())
            filtered_ids = [did for did in mod.source_doc_ids if did in valid_doc_ids]
            if not filtered_ids:
                filtered_ids = [d["id"] for d in docs]
            await conn.execute(
                """
                INSERT INTO knowledge_modules
                (id, conversation_id, title, summary, source_doc_ids, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mod_id,
                    conversation_id,
                    mod.title,
                    mod.summary,
                    json.dumps(filtered_ids, ensure_ascii=False),
                    idx,
                    now,
                ),
            )
            saved_modules.append(
                {
                    "id": mod_id,
                    "conversation_id": conversation_id,
                    "title": mod.title,
                    "summary": mod.summary,
                    "source_doc_ids": filtered_ids,
                    "sort_order": idx,
                    "created_at": now,
                }
            )
        await conn.commit()

    return saved_modules


async def route_chat_message(
    conversation_id: str,
    user_message: str,
    recent_messages: list[dict[str, Any]],
) -> ChatRouteDecision:
    """Interpret user intent (Q&A, delete document, or dispatch quiz generation)."""
    async with get_connection() as conn:
        doc_cur = await conn.execute(
            "SELECT id, filename, content_text, char_count FROM documents WHERE conversation_id = ? ORDER BY created_at ASC",
            (conversation_id,),
        )
        docs = [dict(row) for row in await doc_cur.fetchall()]

        mod_cur = await conn.execute(
            "SELECT id, title, summary, source_doc_ids FROM knowledge_modules WHERE conversation_id = ? ORDER BY sort_order ASC",
            (conversation_id,),
        )
        modules = [dict(row) for row in await mod_cur.fetchall()]

    doc_summary_lines = [
        f"- ID: {d['id']} | 文件名: {d['filename']} ({d['char_count']} 字)"
        for d in docs
    ]
    module_lines = [
        f"- 模块 ID: {m['id']} | 标题: {m['title']} | 摘要: {m['summary']}"
        for m in modules
    ]
    history_lines = [
        f"{m['role']}: {m['content']}" for m in recent_messages[-8:]
    ]
    docs_full_text = "\n\n".join(
        f"### {d['filename']} (ID: {d['id']})\n{d['content_text']}" for d in docs
    )

    system_prompt = (
        "你是 DOC2Drill 的主 Agent（Agent 1），兼任资料答疑助手、资料管理员与出题调度器。\n"
        "根据用户输入与当前资料库状态，判断意图并严格输出 JSON：\n"
        "1. intent = 'qa'：用户询问知识点、要求总结、或普通交流。请直接基于已上传资料认真回答（若尚未上传资料，如实说明并引导上传）。\n"
        "2. intent = 'delete_document'：用户明确要求删除某份已上传的资料文件。在 target_doc_ids 中填入匹配到的资料 ID。\n"
        "3. intent = 'generate_quiz'：用户要求出题/生成练习题/测试。必须满足：\n"
        "   - 若当前没有资料或没有知识模块，不可强行出题，应改为 intent = 'qa' 并提示先上传资料。\n"
        "   - 单次总题量控制在 10~20 题之间（若用户明确指定了较少题量则按用户要求，但不得超过 20 题）。\n"
        "   - 支持题型：single_choice（单选）、multiple_choice（多选）、fill_blank（填空）、short_answer（简答）。若用户未指定题型比例，默认合理搭配单选、填空与简答。\n"
        "   - allocations 中的 module_id 必须严格使用下方提供的真实模块 ID。"
    )

    user_prompt = (
        f"【已上传资料清单】\n{chr(10).join(doc_summary_lines) or '（暂无资料）'}\n\n"
        f"【当前知识模块分批】\n{chr(10).join(module_lines) or '（暂无模块）'}\n\n"
        f"【资料原文】\n{docs_full_text or '（无）'}\n\n"
        f"【近期对话记录】\n{chr(10).join(history_lines) or '（无）'}\n\n"
        f"【当前用户输入】\n{user_message}"
    )

    return await call_llm_structured(
        system_prompt, user_prompt, ChatRouteDecision, role="agent1", max_tokens=4096
    )

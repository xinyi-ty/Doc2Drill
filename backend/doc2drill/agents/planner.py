"""Agent 1: Two-stage knowledge planning, reference profiling, QA retrieval, and routing."""

import asyncio
import hashlib
import json
import re
import uuid
from typing import Any, Literal, Optional

from loguru import logger
from pydantic import BaseModel, Field, model_validator

from doc2drill.config import get_project_config
from doc2drill.database import get_connection, utc_now_iso
from doc2drill.dedup import retrieve_top_chunks
from doc2drill.llm_client import call_llm_structured
from doc2drill.vision import enrich_text_with_vision_descriptions
from doc2drill.weakness import build_weakness_profile, format_weakness_summary

CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")


def estimate_tokens(text: str) -> int:
    """Estimate LLM token count for mixed Chinese/English text without external tokenizers."""
    if not text:
        return 0
    cjk_count = len(CJK_CHAR_RE.findall(text))
    other_count = len(text) - cjk_count
    return max(1, int(cjk_count * 1.5 + other_count * 0.35 + 0.5))


def _estimate_message_tokens(msg: dict[str, Any]) -> int:
    return estimate_tokens(str(msg.get("content") or "")) + 6


class ContextSummaryOutput(BaseModel):
    """Structured stage summary generated when QA history exceeds token watermark."""

    summary: str = Field(..., min_length=1, description="不超过 500 字的对话阶段核心摘要")


class ChunkSummaryOutput(BaseModel):
    """Structured summary for a single document chunk."""

    summary: str = Field(..., min_length=1, description="150字以内的核心考点与概念摘要")


class PlannedModule(BaseModel):
    """Single knowledge module planned by Agent 1."""

    title: str = Field(..., min_length=1, description="模块名称")
    summary: str = Field(..., min_length=1, description="模块涵盖的核心知识点摘要")
    source_chunk_ids: list[str] = Field(
        default_factory=list, description="精确关联的切片 ID 列表"
    )
    source_doc_ids: list[str] = Field(
        default_factory=list, description="关联的资料 ID 列表"
    )


class ModulePlanOutput(BaseModel):
    """Structured module partitioning output."""

    modules: list[PlannedModule] = Field(..., min_length=1, max_length=10)


class ReferenceProfileOutput(BaseModel):
    """Extracted style and covered topics from uploaded reference question banks."""

    style_summary: str = Field(
        ..., min_length=1, description="提问方式、干扰项特征与难度档位总结"
    )
    covered_topics: list[str] = Field(
        default_factory=list, description="参考题库已覆盖的核心考点清单"
    )
    sample_stems: list[str] = Field(
        default_factory=list, description="提取的代表性原题题干（用于查重比对）"
    )


class ModuleAllocation(BaseModel):
    """Per-module question count allocation for Agent 2."""

    module_id: str = Field(..., description="知识模块 ID")
    module_title: str = Field(..., description="知识模块名称")
    single_choice: int = Field(0, ge=0, le=200)
    multiple_choice: int = Field(0, ge=0, le=200)
    fill_blank: int = Field(0, ge=0, le=200)
    short_answer: int = Field(0, ge=0, le=200)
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
        """Ensure total allocated questions fall within configured bounds."""
        cfg = get_project_config().quiz_generation
        total = sum(item.total for item in self.allocations)
        if total < cfg.min_questions or total > cfg.max_questions:
            raise ValueError(
                f"单次总题量必须在 {cfg.min_questions}~{cfg.max_questions} 之间，当前为 {total}"
            )
        return self


class ChatRouteDecision(BaseModel):
    """Structured routing decision for a user message in the conversation."""

    intent: Literal["qa", "delete_document", "generate_quiz", "replan_modules"]
    reply: str = Field(
        ...,
        min_length=1,
        description="返回给用户的对话回复文本（答疑与总结请使用规范 Markdown，如 **加粗**、小标题、列表、代码块或 LaTeX 公式）",
    )
    target_doc_ids: list[str] = Field(
        default_factory=list,
        description="当 intent 为 delete_document 时需要删除的资料 ID 列表",
    )
    quiz_plan: Optional[QuizDispatchPlan] = Field(
        None,
        description="当 intent 为 generate_quiz 时的模块题量分配蓝图",
    )
    module_adjustment_instruction: Optional[str] = Field(
        None,
        description="当 intent 为 replan_modules 时，用户对知识模块划分的具体调整要求",
    )

    @model_validator(mode="after")
    def validate_intent_payload(self) -> "ChatRouteDecision":
        """Ensure required payload fields exist for delete and quiz intents."""
        if self.intent == "delete_document" and not self.target_doc_ids:
            raise ValueError("intent 为 delete_document 时必须提供 target_doc_ids")
        if self.intent == "generate_quiz" and self.quiz_plan is None:
            raise ValueError("intent 为 generate_quiz 时必须提供 quiz_plan")
        return self


_ANCHOR_ID_NORMALIZE_RE = re.compile(r"(\[图片\s+id=)img_[a-zA-Z0-9_]+")


def _chunk_cache_key(heading_path: str, content_text: str) -> str:
    """Compute a deterministic content hash for cross-conversation chunk summary reuse."""
    normalized_text = _ANCHOR_ID_NORMALIZE_RE.sub(r"\1<img>", content_text)
    payload = f"{heading_path or ''}\n{normalized_text}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


async def _summarize_chunks_with_cache(
    pending_chunks: list[dict[str, Any]],
    *,
    max_conc: int,
    usage_context: Optional[dict[str, Optional[str]]] = None,
) -> dict[str, str]:
    """Resolve chunk summaries via global artifact_cache first, then summarize cache misses."""
    if not pending_chunks:
        return {}

    key_by_chunk_id: dict[str, str] = {}
    unique_chunks_by_key: dict[str, dict[str, Any]] = {}
    for ch in pending_chunks:
        cid = str(ch["id"])
        key = _chunk_cache_key(
            str(ch.get("heading_path") or ""), str(ch.get("content_text") or "")
        )
        key_by_chunk_id[cid] = key
        if key not in unique_chunks_by_key:
            unique_chunks_by_key[key] = ch

    keys = list(unique_chunks_by_key.keys())
    placeholders = ",".join("?" for _ in keys)
    async with get_connection() as conn:
        cur = await conn.execute(
            f"""
            SELECT content_sha256, value_text
            FROM artifact_cache
            WHERE cache_type = 'chunk_summary' AND content_sha256 IN ({placeholders})
            """,
            keys,
        )
        cached_by_key = {
            str(r["content_sha256"]): str(r["value_text"])
            for r in await cur.fetchall()
            if str(r["value_text"] or "").strip()
        }

    missing_keys = [k for k in keys if k not in cached_by_key]
    newly_generated: dict[str, str] = {}
    if missing_keys:
        sem = asyncio.Semaphore(max(1, max_conc))

        async def _summarize_one(key: str) -> tuple[str, str]:
            ch = unique_chunks_by_key[key]
            async with sem:
                system_prompt = (
                    "你是文档知识提炼助手。请阅读以下学习资料切片，"
                    "用 150 字以内提炼出核心概念、关键术语、公式或结论要点。"
                )
                user_prompt = (
                    f"【文件】{ch['filename']}\n"
                    f"【章节路径】{ch['heading_path'] or '正文'}\n\n"
                    f"{ch['content_text']}"
                )
                res = await call_llm_structured(
                    system_prompt,
                    user_prompt,
                    ChunkSummaryOutput,
                    role="agent1",
                    max_tokens=512,
                    usage_context=usage_context,
                )
                return key, res.summary.strip()

        pairs = await asyncio.gather(*[_summarize_one(k) for k in missing_keys])
        newly_generated = dict(pairs)
        cached_by_key.update(newly_generated)

        now = utc_now_iso()
        async with get_connection() as conn:
            for key, summary in newly_generated.items():
                await conn.execute(
                    """
                    INSERT INTO artifact_cache (cache_type, content_sha256, value_text, created_at, updated_at)
                    VALUES ('chunk_summary', ?, ?, ?, ?)
                    ON CONFLICT(cache_type, content_sha256)
                    DO UPDATE SET value_text = excluded.value_text, updated_at = excluded.updated_at
                    """,
                    (key, summary, now, now),
                )
            await conn.commit()

    return {
        cid: cached_by_key[key]
        for cid, key in key_by_chunk_id.items()
        if key in cached_by_key
    }


async def summarize_pending_chunks_for_conversation(conversation_id: str) -> None:
    """Stage 1 (Map): concurrently summarize all un-summarized study chunks across documents."""
    async with get_connection() as conn:
        cur = await conn.execute(
            """
            SELECT c.id, c.document_id, d.filename, c.chunk_index, c.heading_path,
                   c.content_text, c.chunk_summary
            FROM document_chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE c.conversation_id = ? AND d.doc_role = 'study_material'
              AND (c.chunk_summary IS NULL OR c.chunk_summary = '')
            ORDER BY d.created_at ASC, c.chunk_index ASC
            """,
            (conversation_id,),
        )
        pending_chunks = [dict(r) for r in await cur.fetchall()]

    if not pending_chunks:
        return

    max_conc = get_project_config().documents.max_concurrent_summaries
    summaries_by_id = await _summarize_chunks_with_cache(
        pending_chunks,
        max_conc=max_conc,
        usage_context={"conversation_id": conversation_id},
    )
    touched_doc_ids = list(dict.fromkeys(str(c["document_id"]) for c in pending_chunks))

    async with get_connection() as conn:
        for chunk_id, summary in summaries_by_id.items():
            await conn.execute(
                "UPDATE document_chunks SET chunk_summary = ? WHERE id = ?",
                (summary, chunk_id),
            )
        for doc_id in touched_doc_ids:
            sum_cur = await conn.execute(
                "SELECT chunk_summary FROM document_chunks WHERE document_id = ? ORDER BY chunk_index ASC",
                (doc_id,),
            )
            doc_summary = "\n".join(
                f"- {r['chunk_summary']}" for r in await sum_cur.fetchall() if r["chunk_summary"]
            )
            await conn.execute(
                "UPDATE documents SET doc_summary = ? WHERE id = ?",
                (doc_summary, doc_id),
            )
        await conn.commit()


async def summarize_document_chunks(document_id: str, filename: str) -> None:
    """Stage 1 (Map): summarize each un-summarized chunk of a newly uploaded document."""
    async with get_connection() as conn:
        cur = await conn.execute(
            """
            SELECT id, chunk_index, heading_path, content_text, chunk_summary
            FROM document_chunks
            WHERE document_id = ?
            ORDER BY chunk_index ASC
            """,
            (document_id,),
        )
        chunks = [dict(r) for r in await cur.fetchall()]

    if not chunks:
        return

    pending = [
        {**c, "filename": filename}
        for c in chunks
        if not str(c.get("chunk_summary") or "").strip()
    ]
    new_summaries = await _summarize_chunks_with_cache(pending, max_conc=3)
    merged = [
        (
            str(c["id"]),
            new_summaries.get(str(c["id"]), str(c.get("chunk_summary") or "")),
        )
        for c in chunks
    ]
    doc_summary = "\n".join(f"- {summary}" for _, summary in merged if summary)

    async with get_connection() as conn:
        for chunk_id, summary in merged:
            if summary:
                await conn.execute(
                    "UPDATE document_chunks SET chunk_summary = ? WHERE id = ?",
                    (summary, chunk_id),
                )
        await conn.execute(
            "UPDATE documents SET doc_summary = ? WHERE id = ?",
            (doc_summary, document_id),
        )
        await conn.commit()


def _normalize_module_chunk_assignments(
    plan_modules: list[PlannedModule],
    chunks: list[dict[str, Any]],
    label_to_chunk_id: Optional[dict[str, str]] = None,
) -> list[tuple[PlannedModule, list[str]]]:
    """Enforce mutually exclusive, 100%-covering chunk assignments across planned modules."""
    if not chunks:
        return [(mod, []) for mod in plan_modules]

    valid_chunk_ids = {str(c["id"]) for c in chunks}
    label_map = {k.upper(): v for k, v in (label_to_chunk_id or {}).items()}
    chunk_order = {str(c["id"]): idx for idx, c in enumerate(chunks)}
    chunk_chars = {
        str(c["id"]): int(c.get("char_count") or len(str(c.get("content_text") or "")))
        for c in chunks
    }

    claimed: set[str] = set()
    assigned_per_mod: list[list[str]] = []

    for mod in plan_modules:
        unique_ids: list[str] = []
        for raw_cid in mod.source_chunk_ids:
            token = str(raw_cid).strip().strip("[]").strip()
            cid = label_map.get(token.upper(), token)
            if cid in valid_chunk_ids and cid not in claimed:
                claimed.add(cid)
                unique_ids.append(cid)
        assigned_per_mod.append(unique_ids)

    orphans = [str(c["id"]) for c in chunks if str(c["id"]) not in claimed]
    empty_indices = [i for i, cids in enumerate(assigned_per_mod) if not cids]

    if empty_indices and orphans:
        for slot_idx, mod_idx in enumerate(empty_indices):
            start = (slot_idx * len(orphans)) // len(empty_indices)
            end = ((slot_idx + 1) * len(orphans)) // len(empty_indices)
            if end > start:
                slice_ids = orphans[start:end]
                assigned_per_mod[mod_idx].extend(slice_ids)
                claimed.update(slice_ids)
        orphans = [cid for cid in orphans if cid not in claimed]

    non_empty_indices = [i for i, cids in enumerate(assigned_per_mod) if cids]
    if not non_empty_indices and plan_modules:
        assigned_per_mod[0] = [str(c["id"]) for c in chunks]
        orphans = []
        non_empty_indices = [0]

    for oid in orphans:
        pos = chunk_order[oid]
        best_mod_idx = min(
            non_empty_indices,
            key=lambda m_idx: (
                min(abs(chunk_order[cid] - pos) for cid in assigned_per_mod[m_idx]),
                sum(chunk_chars[cid] for cid in assigned_per_mod[m_idx]),
            ),
        )
        assigned_per_mod[best_mod_idx].append(oid)

    results: list[tuple[PlannedModule, list[str]]] = []
    all_chunk_ids = [str(c["id"]) for c in chunks]
    for mod, cids in zip(plan_modules, assigned_per_mod):
        effective = cids if cids else all_chunk_ids
        ordered = sorted(effective, key=lambda cid: chunk_order[cid])
        results.append((mod, ordered))
    return results


async def replan_modules(
    conversation_id: str,
    *,
    use_cache: bool = True,
    custom_instruction: Optional[str] = None,
) -> list[dict[str, Any]]:
    """Stage 2 (Reduce): partition study_material chunks into 2-10 knowledge modules."""
    async with get_connection() as conn:
        doc_cur = await conn.execute(
            """
            SELECT id, filename, char_count
            FROM documents
            WHERE conversation_id = ? AND doc_role = 'study_material'
            ORDER BY created_at ASC
            """,
            (conversation_id,),
        )
        docs = [dict(row) for row in await doc_cur.fetchall()]

        if not docs:
            await conn.execute(
                "DELETE FROM knowledge_modules WHERE conversation_id = ?",
                (conversation_id,),
            )
            await conn.commit()
            return []

        chunk_cur = await conn.execute(
            """
            SELECT c.id, c.document_id, d.filename, c.chunk_index, c.heading_path,
                   c.chunk_summary, c.content_text, c.char_count
            FROM document_chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE c.conversation_id = ? AND d.doc_role = 'study_material'
            ORDER BY d.created_at ASC, c.chunk_index ASC
            """,
            (conversation_id,),
        )
        chunks = [dict(row) for row in await chunk_cur.fetchall()]

        existing_mods: list[dict[str, Any]] = []
        if custom_instruction:
            mod_cur = await conn.execute(
                """
                SELECT title, summary, source_chunk_ids
                FROM knowledge_modules
                WHERE conversation_id = ?
                ORDER BY sort_order ASC
                """,
                (conversation_id,),
            )
            existing_mods = [dict(r) for r in await mod_cur.fetchall()]

    valid_doc_ids = {d["id"] for d in docs}
    chunk_to_doc = {c["id"]: c["document_id"] for c in chunks}
    chunk_idx_by_id = {str(c["id"]): idx for idx, c in enumerate(chunks)}

    chunk_hashes = [
        _chunk_cache_key(
            str(c.get("heading_path") or ""), str(c.get("content_text") or "")
        )
        for c in chunks
    ]
    plan_cache_key = hashlib.sha256("\n".join(chunk_hashes).encode("utf-8")).hexdigest()

    label_to_chunk_id: dict[str, str] = {}
    chunk_id_to_label: dict[str, str] = {}
    chunk_map_lines = []
    for idx, c in enumerate(chunks, start=1):
        label = f"K{idx}"
        cid_str = str(c["id"])
        label_to_chunk_id[label] = cid_str
        chunk_id_to_label[cid_str] = label
        snippet = c["chunk_summary"] or c["content_text"][:200]
        chunk_map_lines.append(
            f"- 编号: {label} | 文件: {c['filename']} | "
            f"章节: {c['heading_path'] or '正文'} | 字数: {c['char_count']}\n"
            f"  要点: {snippet}"
        )

    plan_modules: Optional[list[PlannedModule]] = None
    if use_cache and not custom_instruction:
        async with get_connection() as conn:
            cache_row = await (
                await conn.execute(
                    """
                    SELECT value_text FROM artifact_cache
                    WHERE cache_type = 'module_plan' AND content_sha256 = ?
                    """,
                    (plan_cache_key,),
                )
            ).fetchone()
        if cache_row and str(cache_row["value_text"] or "").strip():
            try:
                cached_items = json.loads(str(cache_row["value_text"]))
                reconstructed: list[PlannedModule] = []
                for item in cached_items:
                    c_indices = [
                        int(i)
                        for i in (item.get("chunk_indices") or [])
                        if isinstance(i, int) and 0 <= i < len(chunks)
                    ]
                    reconstructed.append(
                        PlannedModule(
                            title=str(item["title"]),
                            summary=str(item["summary"]),
                            source_chunk_ids=[str(chunks[i]["id"]) for i in c_indices],
                        )
                    )
                if reconstructed:
                    plan_modules = reconstructed
            except Exception as exc:
                logger.debug(f"Ignoring corrupt module_plan cache entry: {exc}")

    if plan_modules is None:
        if custom_instruction:
            existing_lines = []
            for m_idx, em in enumerate(existing_mods, start=1):
                try:
                    raw_cids = json.loads(em.get("source_chunk_ids") or "[]")
                except json.JSONDecodeError:
                    raw_cids = []
                labels = [
                    chunk_id_to_label[str(cid)]
                    for cid in raw_cids
                    if str(cid) in chunk_id_to_label
                ]
                existing_lines.append(
                    f"- 原模块 {m_idx}：{em['title']}（摘要：{em['summary']}；切片：{', '.join(labels) or '无'}）"
                )
            system_prompt = (
                "你是 DOC2Drill 的主控规划器（Agent 1）。用户对当前知识模块划分提出了明确调整要求，"
                "请结合【全量资料的切片考点地图】与【当前已有模块划分】，按【用户调整要求】在已有分块基础上调整优化知识模块（支持 1~10 个模块）。\n"
                "必须严格遵守以下四条约束：\n"
                "1. 优先响应用户要求：按用户的拆分、合并、重命名或范围调整意图修改对应模块。\n"
                "2. 模块边界互斥：每个切片编号（如 K1）原则上只能归属 1 个模块，不可重复。\n"
                "3. 100% 全覆盖：清单中的每一个切片编号都必须被分配到某个模块，严禁遗漏。\n"
                "4. 输出精简紧凑：每个模块给出简明标题、100字以内摘要，并在 source_chunk_ids 中填入短编号列表（如 ['K1', 'K2']）。"
            )
            user_prompt = (
                f"【当前已有模块划分】\n{chr(10).join(existing_lines) or '（暂无）'}\n\n"
                f"【用户调整要求】\n{custom_instruction}\n\n"
                f"【全量资料的切片考点地图】\n{chr(10).join(chunk_map_lines)}"
            )
        else:
            system_prompt = (
                "你是 DOC2Drill 的主控规划器（Agent 1）。请阅读当前对话下全部学习资料的切片考点地图，"
                "将相关切片聚类划分为 2~10 个相对独立的知识模块（若只有 1 个切片可划分为 1 个模块）。\n"
                "必须严格遵守以下四条约束：\n"
                "1. 模块边界互斥：每个切片编号（如 K1）原则上只能归属 1 个最核心模块，不要把同一个切片重复塞进多个模块。\n"
                "2. 100% 全覆盖：清单中的每一个切片编号都必须被分配到某个模块，严禁遗漏。\n"
                "3. 体积尽量均衡：参考每个切片的字数，单模块累计字数尽量控制在 15,000 字以内；超大章节请按子主题拆分。\n"
                "4. 输出精简紧凑：每个模块给出简明标题、100字以内摘要，并在 source_chunk_ids 中填入短编号列表（如 ['K1', 'K2']）。"
            )
            user_prompt = "以下是全量资料的切片考点地图：\n\n" + "\n".join(chunk_map_lines)

        plan = await call_llm_structured(
            system_prompt,
            user_prompt,
            ModulePlanOutput,
            role="agent1",
            temperature=0.0,
            max_tokens=8192,
            usage_context={"conversation_id": conversation_id},
        )
        plan_modules = plan.modules

    normalized_modules = _normalize_module_chunk_assignments(
        plan_modules, chunks, label_to_chunk_id=label_to_chunk_id
    )
    now = utc_now_iso()
    saved_modules: list[dict[str, Any]] = []
    cache_payload: list[dict[str, Any]] = []
    async with get_connection() as conn:
        await conn.execute(
            "DELETE FROM knowledge_modules WHERE conversation_id = ?",
            (conversation_id,),
        )
        for idx, (mod, filtered_chunk_ids) in enumerate(normalized_modules):
            mod_id = str(uuid.uuid4())
            cache_payload.append(
                {
                    "title": mod.title,
                    "summary": mod.summary,
                    "chunk_indices": [
                        chunk_idx_by_id[cid]
                        for cid in filtered_chunk_ids
                        if cid in chunk_idx_by_id
                    ],
                }
            )

            derived_doc_ids = list(
                dict.fromkeys(
                    chunk_to_doc[cid]
                    for cid in filtered_chunk_ids
                    if cid in chunk_to_doc
                )
            )
            filtered_doc_ids = [
                did for did in (mod.source_doc_ids or derived_doc_ids) if did in valid_doc_ids
            ] or derived_doc_ids

            await conn.execute(
                """
                INSERT INTO knowledge_modules
                (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mod_id,
                    conversation_id,
                    mod.title,
                    mod.summary,
                    json.dumps(filtered_doc_ids, ensure_ascii=False),
                    json.dumps(filtered_chunk_ids, ensure_ascii=False),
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
                    "source_doc_ids": filtered_doc_ids,
                    "source_chunk_ids": filtered_chunk_ids,
                    "sort_order": idx,
                    "created_at": now,
                }
            )
        if not custom_instruction and cache_payload:
            await conn.execute(
                """
                INSERT INTO artifact_cache (cache_type, content_sha256, value_text, created_at, updated_at)
                VALUES ('module_plan', ?, ?, ?, ?)
                ON CONFLICT(cache_type, content_sha256)
                DO UPDATE SET value_text = excluded.value_text, updated_at = excluded.updated_at
                """,
                (
                    plan_cache_key,
                    json.dumps(cache_payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        await conn.commit()

    return saved_modules


async def extract_reference_profile(conversation_id: str) -> Optional[dict[str, Any]]:
    """Analyze uploaded reference_bank documents to extract style and covered topics."""
    async with get_connection() as conn:
        cur = await conn.execute(
            """
            SELECT id, filename, content_text
            FROM documents
            WHERE conversation_id = ? AND doc_role = 'reference_bank'
            ORDER BY created_at ASC
            """,
            (conversation_id,),
        )
        ref_docs = [dict(r) for r in await cur.fetchall()]

        if not ref_docs:
            await conn.execute(
                "DELETE FROM reference_profiles WHERE conversation_id = ?",
                (conversation_id,),
            )
            await conn.commit()
            return None

    combined_ref = "\n\n---\n\n".join(
        f"### 参考题库: {d['filename']}\n{d['content_text'][:15000]}" for d in ref_docs
    )
    system_prompt = (
        "你是命题风格分析专家。请分析用户上传的参考题库（历史真题或课后题），"
        "提炼出题风格（提问方式、干扰项特征、难度档位）、已有考点清单以及最多 50 条代表性原题题干。"
    )
    profile = await call_llm_structured(
        system_prompt,
        combined_ref,
        ReferenceProfileOutput,
        role="agent1",
        max_tokens=4096,
        usage_context={"conversation_id": conversation_id},
    )

    now = utc_now_iso()
    profile_id = str(uuid.uuid4())
    async with get_connection() as conn:
        await conn.execute(
            """
            INSERT INTO reference_profiles (id, conversation_id, style_summary, covered_topics, sample_stems, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(conversation_id) DO UPDATE SET
                style_summary = excluded.style_summary,
                covered_topics = excluded.covered_topics,
                sample_stems = excluded.sample_stems,
                updated_at = excluded.updated_at
            """,
            (
                profile_id,
                conversation_id,
                profile.style_summary,
                json.dumps(profile.covered_topics, ensure_ascii=False),
                json.dumps(profile.sample_stems, ensure_ascii=False),
                now,
            ),
        )
        await conn.commit()

    return {
        "style_summary": profile.style_summary,
        "covered_topics": profile.covered_topics,
        "sample_stems": profile.sample_stems,
        "updated_at": now,
    }


def _slice_uncompacted_messages(
    messages: list[dict[str, Any]], compacted_upto_msg_id: Optional[str]
) -> list[dict[str, Any]]:
    """Return only messages added after compacted_upto_msg_id."""
    if not compacted_upto_msg_id:
        return list(messages)
    for idx, msg in enumerate(messages):
        if str(msg.get("id") or "") == compacted_upto_msg_id:
            return list(messages[idx + 1 :])
    return list(messages)


def _select_compaction_split(
    uncompacted_msgs: list[dict[str, Any]], keep_recent_tokens: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split uncompacted messages into (older_to_compact, recent_tail) within token budget."""
    if len(uncompacted_msgs) <= 2:
        return [], list(uncompacted_msgs)

    kept_tokens = 0
    keep_count = 0
    for msg in reversed(uncompacted_msgs):
        msg_tokens = _estimate_message_tokens(msg)
        if keep_count >= 2 and kept_tokens + msg_tokens > keep_recent_tokens:
            break
        kept_tokens += msg_tokens
        keep_count += 1

    # Always compact at least 1 older message when split is triggered.
    if keep_count >= len(uncompacted_msgs):
        keep_count = max(2, len(uncompacted_msgs) - 1)
    split_idx = len(uncompacted_msgs) - keep_count
    return list(uncompacted_msgs[:split_idx]), list(uncompacted_msgs[split_idx:])


async def _compact_conversation_history(
    conversation_id: str,
    existing_summary: str,
    to_compact: list[dict[str, Any]],
) -> str:
    """Compress older QA turns plus any existing summary into <=500 chars via Agent 1."""
    lines = [
        f"{m.get('role', 'user')}: {str(m.get('content') or '')[:1200]}"
        for m in to_compact
    ]
    system_prompt = (
        "你是对话上下文压缩助手。请将早期摘要与待压缩的历史对话合并提炼为一段不超过 500 字的紧凑摘要。\n"
        "保留关键事实：用户的学习目标、已澄清的知识点结论、已执行的出题或资料操作、待继续的追问线索。\n"
        "注意：最新文件清单与知识模块划分会由系统实时注入，不要保留过时的文件状态猜测。"
    )
    user_prompt = (
        f"【已有早期摘要】\n{existing_summary or '（无）'}\n\n"
        f"【待压缩的历史对话】\n{chr(10).join(lines)}"
    )
    res = await call_llm_structured(
        system_prompt,
        user_prompt,
        ContextSummaryOutput,
        role="agent1",
        max_tokens=1024,
        usage_context={"conversation_id": conversation_id},
    )
    return res.summary.strip()


async def get_conversation_context_usage(
    conversation_id: str,
    *,
    prev_compacted_upto_id: Optional[str] = None,
) -> dict[str, Any]:
    """Compute current QA uncompacted token usage ratio and compaction state."""
    async with get_connection() as conn:
        conv_cur = await conn.execute(
            "SELECT context_summary, compacted_upto_msg_id FROM conversations WHERE id = ?",
            (conversation_id,),
        )
        conv_row = await conv_cur.fetchone()
        msg_cur = await conn.execute(
            """
            SELECT id, role, content FROM messages
            WHERE conversation_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (conversation_id,),
        )
        all_msgs = [dict(r) for r in await msg_cur.fetchall()]

    summary = str(conv_row["context_summary"] or "").strip() if conv_row else ""
    upto_id = str(conv_row["compacted_upto_msg_id"]) if (conv_row and conv_row["compacted_upto_msg_id"]) else None
    uncompacted = _slice_uncompacted_messages(all_msgs, upto_id)
    used_tokens = sum(_estimate_message_tokens(m) for m in uncompacted)
    max_tokens = max(1, get_project_config().llm.compact_trigger_history_tokens)
    usage_ratio = round(min(1.0, used_tokens / max_tokens), 4)
    return {
        "used_tokens": used_tokens,
        "max_tokens": max_tokens,
        "usage_ratio": usage_ratio,
        "uncompacted_messages": len(uncompacted),
        "has_summary": bool(summary),
        "context_summary": summary,
        "compacted_this_turn": bool(
            upto_id and upto_id != (prev_compacted_upto_id or None)
        ),
    }


async def route_chat_message(
    conversation_id: str,
    user_message: str,
    recent_messages: list[dict[str, Any]],
    uploaded_images: Optional[list[tuple[str, bytes]]] = None,
) -> ChatRouteDecision:
    """Interpret user intent with token-watermark auto-compaction and cache-friendly prefix layout."""
    async with get_connection() as conn:
        conv_cur = await conn.execute(
            "SELECT context_summary, compacted_upto_msg_id FROM conversations WHERE id = ?",
            (conversation_id,),
        )
        conv_meta = await conv_cur.fetchone()

        doc_cur = await conn.execute(
            "SELECT id, filename, doc_role, char_count FROM documents WHERE conversation_id = ? ORDER BY created_at ASC",
            (conversation_id,),
        )
        docs = [dict(row) for row in await doc_cur.fetchall()]

        mod_cur = await conn.execute(
            "SELECT id, title, summary FROM knowledge_modules WHERE conversation_id = ? ORDER BY sort_order ASC",
            (conversation_id,),
        )
        modules = [dict(row) for row in await mod_cur.fetchall()]

        chunk_cur = await conn.execute(
            """
            SELECT c.id, c.heading_path, c.content_text, d.filename
            FROM document_chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE c.conversation_id = ? AND d.doc_role = 'study_material'
            """,
            (conversation_id,),
        )
        all_chunks = [dict(row) for row in await chunk_cur.fetchall()]

    context_summary = (
        str(conv_meta["context_summary"] or "").strip() if conv_meta else ""
    )
    compacted_upto_id = (
        str(conv_meta["compacted_upto_msg_id"])
        if (conv_meta and conv_meta["compacted_upto_msg_id"])
        else None
    )
    uncompacted_msgs = _slice_uncompacted_messages(recent_messages, compacted_upto_id)

    top_chunks = retrieve_top_chunks(user_message, all_chunks, top_k=6)
    retrieved_text = "\n\n---\n\n".join(
        f"### {c['filename']} | {c['heading_path'] or '正文'}\n{c['content_text']}"
        for c in top_chunks
    )
    if retrieved_text:
        retrieved_text = await enrich_text_with_vision_descriptions(
            conversation_id, retrieved_text
        )

    doc_summary_lines = [
        f"- ID: {d['id']} | 文件名: {d['filename']} | 类型: {d['doc_role']} ({d['char_count']} 字)"
        for d in docs
    ]
    module_lines = [
        f"- 模块 ID: {m['id']} | 标题: {m['title']} | 摘要: {m['summary']}"
        for m in modules
    ]
    weakness_profile = await build_weakness_profile(conversation_id)
    weakness_text = format_weakness_summary(weakness_profile)
    proj_cfg = get_project_config()
    max_q = proj_cfg.quiz_generation.max_questions
    llm_cfg = proj_cfg.llm

    def _build_system_prompt(summary_text: str) -> str:
        return (
            "你是 DOC2Drill 的主 Agent（Agent 1），兼任资料答疑助手、资料管理员与出题调度器。\n"
            "根据用户输入与当前资料库状态，判断意图并严格输出 JSON：\n"
            "1. intent = 'qa'：用户询问知识点、要求总结、上传图片提问或普通交流。请结合当前知识模块、检索到的原文切片（含【关联图片视觉精解】）以及用户上传的图片认真回答，并使用清晰的 Markdown 格式组织内容（使用 ### 小标题、**加粗** 突出核心概念与关键术语、项目符号或编号列表，以及必要的表格/代码块/$...$ 或 $$...$$ 数学公式）；严禁在回复中直接输出内部 `[图片 id=...]` 占位标记。\n"
            "2. intent = 'delete_document'：用户明确要求删除某份已上传的资料或参考题库文件。在 target_doc_ids 中填入匹配到的资料 ID。\n"
            "3. intent = 'generate_quiz'：用户要求出题/生成练习题/自适应强化补题。必须满足：\n"
            "   - 若当前没有学习资料或知识模块，不可强行出题，应改为 intent = 'qa' 并提示先上传学习资料。\n"
            f"   - 单次总题量支持 1~{max_q} 题（默认 10~50 题，若用户指定了 50~200 题则按用户要求分配）。\n"
            "   - 支持题型：single_choice（单选）、multiple_choice（多选）、fill_blank（填空）、short_answer（简答）。\n"
            "   - allocations 中的 module_id 必须严格使用下方提供的真实模块 ID。\n"
            "   - 若存在学习薄弱点画像且用户要求针对薄弱点出题/自适应巩固，请按建议权重提高低正确率模块的题量占比，并在 focus 中点明高频薄弱考点以生成变式题，同时对已熟练掌握模块降频或提升难度。\n"
            "4. intent = 'replan_modules'：用户对当前知识模块划分不满意，明确要求按自己的要求重新调整、合并、拆分或重命名模块（如“把某章拆成两个模块”、“精简成4个模块”、“按自己的方式重新划分”）。在 module_adjustment_instruction 中清晰概括调整要求；若当前没有学习资料，改为 intent = 'qa' 并提示先上传资料。\n\n"
            f"【已上传文件清单】\n{chr(10).join(doc_summary_lines) or '（暂无文件）'}\n\n"
            f"【当前知识模块分批】\n{chr(10).join(module_lines) or '（暂无模块）'}\n\n"
            f"【早期对话摘要】\n{summary_text or '（暂无）'}"
        )

    user_prompt = (
        f"【学习薄弱点画像（自适应出题参考）】\n{weakness_text}\n\n"
        f"【相关资料切片（Top-K 检索）】\n{retrieved_text or '（无）'}\n\n"
        f"【当前用户输入】\n{user_message}"
    )

    system_prompt = _build_system_prompt(context_summary)
    history_tokens = sum(_estimate_message_tokens(m) for m in uncompacted_msgs)
    total_estimated = (
        estimate_tokens(system_prompt) + history_tokens + estimate_tokens(user_prompt)
    )

    if len(uncompacted_msgs) > 2 and (
        history_tokens >= llm_cfg.compact_trigger_history_tokens
        or total_estimated >= llm_cfg.compact_max_total_tokens
    ):
        to_compact, kept_tail = _select_compaction_split(
            uncompacted_msgs, llm_cfg.compact_keep_recent_tokens
        )
        if to_compact:
            try:
                new_summary = await _compact_conversation_history(
                    conversation_id, context_summary, to_compact
                )
                new_upto_id = str(to_compact[-1].get("id") or "")
                if new_upto_id:
                    async with get_connection() as conn:
                        await conn.execute(
                            "UPDATE conversations SET context_summary = ?, compacted_upto_msg_id = ? WHERE id = ?",
                            (new_summary, new_upto_id, conversation_id),
                        )
                        await conn.commit()
                    context_summary = new_summary
                    uncompacted_msgs = kept_tail
                    system_prompt = _build_system_prompt(context_summary)
            except Exception as exc:
                logger.warning(
                    f"Pre-flight context compaction failed for {conversation_id}, keeping uncompacted window: {exc}"
                )

    history_messages = [
        {"role": str(m["role"]), "content": str(m["content"])}
        for m in uncompacted_msgs
        if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()
    ]

    return await call_llm_structured(
        system_prompt,
        user_prompt,
        ChatRouteDecision,
        role="agent1",
        max_tokens=4096,
        history_messages=history_messages,
        images=uploaded_images,
        usage_context={"conversation_id": conversation_id},
    )

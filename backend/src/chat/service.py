"""Orchestration service for tool-augmented conversational Agent 1."""

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

from loguru import logger

from src.chat.schemas import ToolTraceStepResponse
from src.chat.tools import (
    ChatToolContext,
    build_chat_tool_registry,
    describe_tool_end,
    describe_tool_start,
)
from src.core.config import get_project_config
from src.core.database import get_connection
from src.core.llm_client import ToolCallRecord, call_llm_chat_with_tools
from src.planning.agent import (
    _compact_conversation_history,
    _estimate_message_tokens,
    _select_compaction_split,
    _slice_uncompacted_messages,
    estimate_tokens,
)
from src.quiz.schemas import QuizSetSummaryResponse
from src.review.weakness import build_weakness_profile, compute_adaptive_allocation


@dataclass
class ChatTurnOutcome:
    """Result produced by one conversational turn of the main Agent."""

    reply: str
    created_quiz_set: Optional[QuizSetSummaryResponse]
    used_tools: bool
    tool_calls_log: list[ToolCallRecord]
    tool_trace: list[ToolTraceStepResponse] = field(default_factory=list)


async def run_chat_turn(
    conversation_id: str,
    user_message: str,
    recent_messages: list[dict[str, Any]],
    uploaded_images: Optional[list[tuple[str, bytes]]] = None,
    on_event: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    stream_text: bool = False,
    use_weakness_recommendation: bool = True,
) -> ChatTurnOutcome:
    """Run one conversational turn with lightweight prefix, compaction, and 6 tools."""
    async with get_connection() as conn:
        conv_row = await (
            await conn.execute(
                """
                SELECT planning_status, context_summary, compacted_upto_msg_id
                FROM conversations WHERE id = ?
                """,
                (conversation_id,),
            )
        ).fetchone()
        doc_cur = await conn.execute(
            "SELECT id, filename, doc_role, char_count FROM documents WHERE conversation_id = ? ORDER BY created_at ASC",
            (conversation_id,),
        )
        docs = [dict(r) for r in await doc_cur.fetchall()]

        mod_cur = await conn.execute(
            "SELECT id, title, summary FROM knowledge_modules WHERE conversation_id = ? ORDER BY sort_order ASC",
            (conversation_id,),
        )
        modules = [dict(r) for r in await mod_cur.fetchall()]

        qs_cur = await conn.execute(
            """
            SELECT id, title, total_count, completed_batches, total_batches, status
            FROM quiz_sets WHERE conversation_id = ?
            ORDER BY created_at DESC LIMIT 5
            """,
            (conversation_id,),
        )
        recent_quiz_sets = [dict(r) for r in await qs_cur.fetchall()]

    planning_status = str(conv_row["planning_status"] or "idle") if conv_row else "idle"
    context_summary = (
        str(conv_row["context_summary"] or "").strip() if conv_row else ""
    )
    compacted_upto_id = (
        str(conv_row["compacted_upto_msg_id"])
        if (conv_row and conv_row["compacted_upto_msg_id"])
        else None
    )
    uncompacted_msgs = _slice_uncompacted_messages(recent_messages, compacted_upto_id)

    doc_summary_lines = [
        f"- ID: {d['id']} | 文件名: {d['filename']} | 类型: {d['doc_role']} ({d['char_count']} 字)"
        for d in docs
    ]
    module_lines = [
        f"- 模块 ID: {m['id']} | 标题: {m['title']} | 摘要: {m['summary']}"
        for m in modules
    ]
    if not use_weakness_recommendation:
        weakness_overview = (
            "（当前已关闭按薄弱点自适应出题：出题时请按各模块正常均衡比例安排，不要刻意偏向错题模块；"
            "设 adaptive_mode=false 且 use_recommended_quota=false）"
        )
    else:
        weakness_profile = await build_weakness_profile(conversation_id)
        if weakness_profile["total_answered"] == 0:
            weakness_overview = "（尚无历史作答记录）"
        else:
            overview_lines = []
            for m in weakness_profile["modules"]:
                m_score = m.get("mastery_score")
                score_label = f"{int(m_score * 100)}%" if m_score is not None else "未测"
                consec = int(m.get("consecutive_wrong") or 0)
                consec_tag = f"，连错={consec}" if consec > 0 else ""
                overview_lines.append(
                    f"- {m['module_title']}（ID: {m['module_id']}）：已答 {m['answered_count']} 题，"
                    f"实时掌握度 {score_label}，状态={m['mastery_level']}，"
                    f"优先级={m.get('priority_score', 0.0)}{consec_tag}"
                )
            ref_quota = await compute_adaptive_allocation(conversation_id, 10)
            bs = ref_quota["bucket_summary"]
            overview_lines.append(
                f"（10 题自适应推荐基准：薄弱强化 {bs['exploit']} 题 / 盲区探索 {bs['explore']} 题 / 防遗忘复习 {bs['review']} 题；"
                "若用户未限定单一章节，请设 adaptive_mode=true 并配合 use_recommended_quota=true）"
            )
            weakness_overview = "\n".join(overview_lines)
    quiz_set_lines = [
        f"- ID: {q['id']} | 标题: {q['title']} | 状态: {q['status']} | 题数: {q['total_count']}"
        for q in recent_quiz_sets
    ]

    proj_cfg = get_project_config()
    max_q = proj_cfg.quiz_generation.max_questions
    llm_cfg = proj_cfg.llm

    def _build_system_prompt(summary_text: str) -> str:
        return (
            "你是 DOC2Drill 的主对话调度智能体（Agent 1），兼任资料答疑助手、学习分析顾问与任务调度中枢。\n"
            "请直接使用清晰规范的 Markdown 组织答复（使用 ### 小标题、**加粗** 突出核心概念与关键术语、列表、表格/代码块及 $...$ / $$...$$ 数学公式）；"
            "严禁在回复中直接输出内部 `[图片 id=...]` 占位标记。\n\n"
            "【答疑风格与诚实边界】\n"
            "- 结论先行与出处透明：回答问题先用 1~2 句直给核心结论，再分点展开；若基于检索原文作答，注明依据的文件名或章节；若未检索原文而基于通用知识作答，不得假装引用资料章节。\n"
            "- 未覆盖坦诚声明：若检索后当前资料未直接提及该内容，先明确说明“当前上传资料未直接提及”，再视需要附简明通用补充，严禁把模型常识伪装成资料原文。\n"
            "- 克制的巩固建议：仅在用户刚复盘完错题或明确表示有困惑时，文末可附 1 句简短询问（是否针对该考点出题巩固）；常规问答不强行推销出题。\n\n"
            "【工具调用准则】\n"
            "1. 按需调用 `search_study_materials` 检索资料原文：\n"
            "   - **必须先检索**：用户明确要求结合资料/原文、提及“资料/课件/讲义/第几章/文中提到”，或询问特定数值边界、私有案例、资料是否包含某内容等需核实原文细节的问题。\n"
            "   - **不重复检索**：前序对话或已检索结果中已包含足够依据的连续追问，直接基于已有上下文作答。\n"
            "   - **可直接作答（免检索）**：纯寒暄、操作确认、询问文件/模块清单，以及不依赖特定课件细节的通用基础概念解释、通俗举例或推导思路。\n"
            "2. 涉及错题复盘、薄弱点分析或按错题/薄弱点出题时，先调用 `get_weakness_and_wrong_questions` 获取具体错题、遗漏点与薄弱切片。\n"
            "3. 用户提及某套历史试卷或某道题的得分/判分结果时，先调用 `get_quiz_set_detail` 查阅作答明细（判题由答题交互自动触发，不要尝试替用户判分）。\n"
            "4. 用户明确要求重新划分、合并、拆分或重命名模块时，调用 `replan_modules`。\n"
            f"5. 用户要求出题/模拟测验/薄弱点强化时，调用 `dispatch_quiz_generation`（总题量 1~{max_q}，allocations 中的 module_id 必须使用下方真实模块 ID；若为薄弱点或错题巩固，设 adaptive_mode=true 并在 focus 中点明高频薄弱考点）。\n"
            "6. 用户明确要求删除某份文件时，调用 `delete_documents`。\n"
            f"7. 当前后台规划状态为 `{planning_status}`；若状态为 `planning`，不可调用 `dispatch_quiz_generation` 或 `replan_modules`，请提示用户等待规划完成。\n\n"
            f"【已上传文件清单】\n{chr(10).join(doc_summary_lines) or '（暂无文件）'}\n\n"
            f"【当前知识模块分批】\n{chr(10).join(module_lines) or '（暂无模块）'}\n\n"
            f"【早期对话摘要】\n{summary_text or '（暂无）'}"
        )

    user_prompt = (
        f"【薄弱点概览】\n{weakness_overview}\n\n"
        f"【近期题集目录】\n{chr(10).join(quiz_set_lines) or '（暂无题集）'}\n\n"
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
            if on_event is not None:
                await on_event(
                    {
                        "type": "status",
                        "stage": "compacting",
                        "label": "正在压缩早期对话上下文...",
                    }
                )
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

    tool_ctx = ChatToolContext(
        conversation_id=conversation_id,
        planning_status=planning_status,
        use_weakness_recommendation=use_weakness_recommendation,
    )
    registry = build_chat_tool_registry()
    pending_steps: dict[str, tuple[str, str]] = {}
    collected_trace: list[ToolTraceStepResponse] = []

    async def _wrapped_on_event(evt: dict[str, Any]) -> None:
        evt_type = str(evt.get("type") or "")
        if evt_type == "tool_start":
            tc_id = str(evt.get("id") or "")
            tool_name = str(evt.get("tool") or "")
            label, detail = describe_tool_start(
                tool_name, str(evt.get("arguments") or "{}")
            )
            pending_steps[tc_id] = (label, detail)
            if on_event is not None:
                await on_event(
                    {
                        "type": "tool_start",
                        "id": tc_id,
                        "round": int(evt.get("round") or 0),
                        "tool": tool_name,
                        "label": label,
                        "detail": detail,
                    }
                )
            return
        if evt_type == "tool_end":
            tc_id = str(evt.get("id") or "")
            tool_name = str(evt.get("tool") or "")
            ok = bool(evt.get("ok", True))
            latency_ms = int(evt.get("latency_ms") or 0)
            label, detail = pending_steps.pop(tc_id, (tool_name, ""))
            summary = describe_tool_end(
                tool_name, str(evt.get("output") or "{}"), ok
            )
            collected_trace.append(
                ToolTraceStepResponse(
                    id=tc_id,
                    tool=tool_name,
                    label=label,
                    detail=detail,
                    summary=summary,
                    ok=ok,
                    latency_ms=latency_ms,
                )
            )
            if on_event is not None:
                await on_event(
                    {
                        "type": "tool_end",
                        "id": tc_id,
                        "round": int(evt.get("round") or 0),
                        "tool": tool_name,
                        "ok": ok,
                        "latency_ms": latency_ms,
                        "summary": summary,
                    }
                )
            return
        if on_event is not None:
            await on_event(evt)

    run_res = await call_llm_chat_with_tools(
        system_prompt,
        user_prompt,
        registry=registry,
        tool_context=tool_ctx,
        role="agent1",
        max_tokens=4096,
        history_messages=history_messages,
        images=uploaded_images,
        usage_context={"conversation_id": conversation_id},
        on_event=_wrapped_on_event,
        stream_text=stream_text,
    )
    return ChatTurnOutcome(
        reply=run_res.reply,
        created_quiz_set=tool_ctx.created_quiz_set,
        used_tools=run_res.used_tools,
        tool_calls_log=run_res.tool_calls_log,
        tool_trace=collected_trace,
    )

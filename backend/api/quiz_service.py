"""Background orchestration for Agent 2 quiz generation."""

import asyncio
import json
import uuid

from loguru import logger

from doc2drill.agents.generator import GeneratedQuestion, generate_module_questions
from doc2drill.agents.planner import QuizDispatchPlan
from doc2drill.database import get_connection, utc_now_iso

_background_tasks: set[asyncio.Task[None]] = set()


async def _run_quiz_generation(
    quiz_set_id: str, conversation_id: str, quiz_plan: QuizDispatchPlan
) -> None:
    """Execute Agent 2 serially per module and persist generated questions."""
    try:
        async with get_connection() as conn:
            doc_cur = await conn.execute(
                "SELECT id, filename, content_text FROM documents WHERE conversation_id = ?",
                (conversation_id,),
            )
            docs_by_id = {row["id"]: dict(row) for row in await doc_cur.fetchall()}

            mod_cur = await conn.execute(
                "SELECT id, title, summary, source_doc_ids FROM knowledge_modules WHERE conversation_id = ?",
                (conversation_id,),
            )
            modules_by_id = {row["id"]: dict(row) for row in await mod_cur.fetchall()}

        all_generated: list[tuple[str, str, GeneratedQuestion]] = []
        for alloc in quiz_plan.allocations:
            if alloc.total <= 0:
                continue
            mod_row = modules_by_id.get(alloc.module_id)
            if mod_row:
                doc_ids = json.loads(mod_row["source_doc_ids"])
                mod_docs = [docs_by_id[did] for did in doc_ids if did in docs_by_id]
                if not mod_docs:
                    mod_docs = list(docs_by_id.values())
                mod_title = mod_row["title"]
                mod_summary = mod_row["summary"]
            else:
                mod_docs = list(docs_by_id.values())
                mod_title = alloc.module_title
                mod_summary = alloc.focus

            module_text = "\n\n---\n\n".join(
                f"### {d['filename']}\n{d['content_text']}" for d in mod_docs
            )
            questions = await generate_module_questions(
                module_title=mod_title,
                module_summary=mod_summary,
                module_text=module_text,
                allocation=alloc,
                style_notes=quiz_plan.style_notes,
            )
            for q in questions:
                all_generated.append((alloc.module_id, mod_title, q))

        now = utc_now_iso()
        async with get_connection() as conn:
            for idx, (mod_id, mod_title, q) in enumerate(all_generated):
                q_id = str(uuid.uuid4())
                attempt_id = str(uuid.uuid4())
                await conn.execute(
                    """
                    INSERT INTO questions
                    (id, quiz_set_id, module_id, module_title, question_type, stem,
                     options, correct_answer, answer_hint, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        q_id,
                        quiz_set_id,
                        mod_id,
                        mod_title,
                        q.question_type,
                        q.stem,
                        json.dumps(q.options, ensure_ascii=False)
                        if q.options is not None
                        else None,
                        json.dumps(q.correct_answer, ensure_ascii=False),
                        q.answer_hint,
                        idx,
                    ),
                )
                await conn.execute(
                    """
                    INSERT INTO question_attempts
                    (id, question_id, quiz_set_id, grading_status)
                    VALUES (?, ?, ?, 'unanswered')
                    """,
                    (attempt_id, q_id, quiz_set_id),
                )

            await conn.execute(
                """
                UPDATE quiz_sets
                SET status = 'ready', total_count = ?
                WHERE id = ?
                """,
                (len(all_generated), quiz_set_id),
            )
            await conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            await conn.commit()

        logger.info(
            f"Quiz set {quiz_set_id} generated with {len(all_generated)} questions"
        )
    except Exception as exc:
        logger.exception(f"Quiz generation failed for {quiz_set_id}: {exc}")
        async with get_connection() as conn:
            await conn.execute(
                """
                UPDATE quiz_sets
                SET status = 'failed', error_message = ?
                WHERE id = ?
                """,
                (str(exc), quiz_set_id),
            )
            await conn.commit()


def spawn_quiz_generation(
    quiz_set_id: str, conversation_id: str, quiz_plan: QuizDispatchPlan
) -> None:
    """Launch background quiz generation without blocking the chat HTTP response."""
    task = asyncio.create_task(
        _run_quiz_generation(quiz_set_id, conversation_id, quiz_plan)
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)

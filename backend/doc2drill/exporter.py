"""Markdown exporter for quiz sets and wrong-question notebooks."""

import json
import re
from typing import Any

from doc2drill.database import get_connection
from doc2drill.exceptions import NotFoundError

SAFE_FILENAME_RE = re.compile(r'[\\/:*?"<>|]+')

TYPE_LABELS = {
    "single_choice": "单选题",
    "multiple_choice": "多选题",
    "fill_blank": "填空题",
    "short_answer": "简答题",
}

VERDICT_LABELS = {
    "correct": "正确",
    "partial": "部分正确",
    "incorrect": "错误",
}


def sanitize_filename(name: str) -> str:
    """Remove characters disallowed in file names."""
    cleaned = SAFE_FILENAME_RE.sub("_", name).strip()
    return cleaned or "quiz_export"


def _format_answer(val: Any) -> str:
    if val is None:
        return "（未作答）"
    if isinstance(val, list):
        return "、".join(str(x) for x in val) if val else "（未作答）"
    return str(val)


async def build_quiz_set_markdown(
    quiz_set_id: str, scope: str = "all"
) -> tuple[str, str, int]:
    """Build formatted Markdown content for a quiz set (all or wrong questions)."""
    async with get_connection() as conn:
        qs_row = await (
            await conn.execute(
                "SELECT id, title, created_at FROM quiz_sets WHERE id = ?",
                (quiz_set_id,),
            )
        ).fetchone()
        if not qs_row:
            raise NotFoundError("题集不存在")

        q_cur = await conn.execute(
            """
            SELECT q.id, q.module_title, q.question_type, q.stem, q.options,
                   q.correct_answer, q.answer_hint, q.sort_order,
                   a.user_answer, a.verdict, a.score, a.explanation,
                   a.hit_points, a.missed_points
            FROM questions q
            LEFT JOIN question_attempts a ON a.question_id = q.id
            WHERE q.quiz_set_id = ?
            ORDER BY q.sort_order ASC
            """,
            (quiz_set_id,),
        )
        rows = [dict(r) for r in await q_cur.fetchall()]

    if scope == "wrong":
        rows = [r for r in rows if r["verdict"] in ("incorrect", "partial")]

    scope_label = "错题集" if scope == "wrong" else "完整题集"
    lines: list[str] = [
        f"# {qs_row['title']}（{scope_label}）",
        "",
        f"- 题目数量：{len(rows)} 题",
        f"- 创建时间：{qs_row['created_at']}",
        "",
    ]

    if not rows:
        lines.append("当前筛选范围内暂无题目。")
    else:
        for idx, r in enumerate(rows, start=1):
            q_type = TYPE_LABELS.get(r["question_type"], r["question_type"])
            lines.append(f"## 第 {idx} 题 [{q_type}] · {r['module_title']}")
            lines.append("")
            lines.append(r["stem"])
            lines.append("")

            options = json.loads(r["options"]) if r["options"] else None
            if options:
                for opt in options:
                    lines.append(f"- {opt}")
                lines.append("")

            correct_ans = json.loads(r["correct_answer"])
            user_ans = (
                json.loads(r["user_answer"]) if r["user_answer"] is not None else None
            )
            verdict_text = VERDICT_LABELS.get(r["verdict"] or "", "未批改")
            score_text = f"{r['score']} 分" if r["score"] is not None else "-"

            lines.append(f"- **你的作答**：{_format_answer(user_ans)}")
            lines.append(f"- **标准答案**：{_format_answer(correct_ans)}")
            lines.append(f"- **判分结果**：{verdict_text}（{score_text}）")

            hit_pts = json.loads(r["hit_points"]) if r.get("hit_points") else []
            missed_pts = (
                json.loads(r["missed_points"]) if r.get("missed_points") else []
            )
            if hit_pts:
                lines.append(f"- **命中要点**：{'；'.join(hit_pts)}")
            if missed_pts:
                lines.append(f"- **遗漏要点**：{'；'.join(missed_pts)}")

            explanation = r["explanation"] or r["answer_hint"]
            lines.append(f"- **解析说明**：{explanation}")
            lines.append("")

    filename = f"{sanitize_filename(qs_row['title'])}_{scope_label}.md"
    return "\n".join(lines), filename, len(rows)

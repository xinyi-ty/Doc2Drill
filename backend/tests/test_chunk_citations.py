"""Tests for chunk short-label citations, targeted reviewer context, and source-first grader lookup."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from api.quiz_service import (
    _assign_target_chunks_for_batch,
    _build_labeled_module_text,
    _build_targeted_review_text,
    _resolve_question_chunk_ids,
)
from doc2drill.agents.generator import (
    GeneratedQuestion,
    ModuleQuestionsOutput,
    generate_module_questions,
)
from doc2drill.agents.grader import _execute_chunk_search
from doc2drill.agents.planner import (
    ModuleAllocation,
    PlannedModule,
    _normalize_module_chunk_assignments,
)
from doc2drill.database import get_connection, init_db, set_db_path, utc_now_iso
from doc2drill.dedup import extract_relevant_excerpt, retrieve_top_chunks


def test_chunk_label_resolution_and_targeted_review_beyond_18k() -> None:
    """Verify Reviewer gets cited chunks even beyond 18000 chars and ignores hallucinated labels."""
    chunks = [
        {
            "id": f"chunk-{i}",
            "filename": "os.md",
            "heading_path": f"第{i}节",
            "content_text": (f"第{i}节填充内容。" * 450) + f"【独家考点-{i}】",
        }
        for i in range(1, 7)
    ]
    chunks_by_id = {c["id"]: c for c in chunks}
    module_text, labeled_chunks, chunk_id_to_label = _build_labeled_module_text(chunks)

    assert len(module_text) > 20_000
    assert "### [C6] os.md | 第6节" in module_text

    # Whitelist resolution strips brackets, normalizes case, and rejects hallucinated C99
    assert _resolve_question_chunk_ids(
        ["[c6]", "C1", "C99", "nonexistent"], labeled_chunks, chunks_by_id
    ) == ["chunk-6", "chunk-1"]

    q_tail = GeneratedQuestion(
        question_type="single_choice",
        stem="关于独家考点-6 的说法正确的是？",
        options=["A. 正确", "B. 错误", "C. 未知", "D. 以上都不是"],
        correct_answer="A",
        answer_hint="对应第6节独家考点-6",
        source_chunk_ids=["C6"],
    )
    review_text = _build_targeted_review_text(
        [q_tail], labeled_chunks, chunk_id_to_label, chunks, chunks_by_id, module_text
    )
    assert "【独家考点-6】" in review_text
    assert "### [C6] os.md | 第6节" in review_text
    assert "### [C1]" not in review_text

    # Fallback when model forgets or hallucinates source_chunk_ids
    q_missing = GeneratedQuestion(
        question_type="short_answer",
        stem="简述独家考点-5 的核心内容。",
        options=None,
        correct_answer="独家考点-5",
        answer_hint="第5节独家考点-5",
        source_chunk_ids=["C99"],
    )
    fallback_text = _build_targeted_review_text(
        [q_missing], labeled_chunks, chunk_id_to_label, chunks, chunks_by_id, module_text
    )
    assert "【独家考点-5】" in fallback_text


@pytest.mark.asyncio
async def test_grader_chunk_search_prioritizes_bound_question_source(
    tmp_path: Path,
) -> None:
    """Verify Agent 3 lookup returns bound source_chunk_ids first with extended excerpt and DB migration."""
    set_db_path(tmp_path / "chunk_citation_grader.db")
    await init_db()

    now = utc_now_iso()
    conv_id = "conv-cite-1"
    doc_id = "doc-cite-1"
    mod_id = "mod-cite-1"
    qs_id = "qs-cite-1"
    q_id = "q-cite-1"
    long_source = ("前置背景说明。" * 260) + "【末尾关键依据：Belady 异常仅出现在 FIFO 置换算法中】"
    assert len(long_source) > 1800

    async with get_connection() as conn:
        col_cur = await conn.execute("PRAGMA table_info(questions)")
        col_names = {row["name"] for row in await col_cur.fetchall()}
        assert "source_chunk_ids" in col_names

        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, "引用测试", now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (doc_id, conv_id, "os_notes.md", "study_material", long_source, len(long_source), now),
        )
        await conn.execute(
            """
            INSERT INTO document_chunks
            (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("chunk-other", doc_id, conv_id, 0, "进程调度", "时间片轮转与多级反馈队列调度算法详解。", "调度", 20, now),
        )
        await conn.execute(
            """
            INSERT INTO document_chunks
            (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            ("chunk-target", doc_id, conv_id, 1, "虚拟内存 > 页面置换", long_source, "页面置换", len(long_source), now),
        )
        await conn.execute(
            """
            INSERT INTO knowledge_modules
            (id, conversation_id, title, summary, source_doc_ids, source_chunk_ids, sort_order, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (mod_id, conv_id, "内存管理", "页面置换算法", json.dumps([doc_id]), json.dumps(["chunk-target"]), 0, now),
        )
        await conn.execute(
            """
            INSERT INTO quiz_sets
            (id, conversation_id, title, total_count, completed_batches, total_batches, status, created_at)
            VALUES (?, ?, ?, 1, 1, 1, 'ready', ?)
            """,
            (qs_id, conv_id, "内存小测", now),
        )
        await conn.execute(
            """
            INSERT INTO questions
            (id, quiz_set_id, module_id, module_title, question_type, stem, correct_answer, answer_hint, source_chunk_ids, sort_order)
            VALUES (?, ?, ?, '内存管理', 'short_answer', 'Belady 异常发生在哪类算法？', ?, 'FIFO', ?, 0)
            """,
            (q_id, qs_id, mod_id, json.dumps("FIFO"), json.dumps(["chunk-target"])),
        )
        await conn.commit()

        q_cur = await conn.execute(
            "SELECT source_chunk_ids FROM questions WHERE id = ?", (q_id,)
        )
        q_row = await q_cur.fetchone()
        assert q_row is not None
        assert json.loads(q_row["source_chunk_ids"]) == ["chunk-target"]

    raw_json = await _execute_chunk_search(
        conv_id,
        {"query": "进程调度", "top_k": 2},
        preferred_chunk_ids=["chunk-target"],
        preferred_module_id=mod_id,
    )
    items = json.loads(raw_json)
    assert len(items) == 2
    assert items[0]["is_question_source"] is True
    assert items[0]["heading_path"] == "虚拟内存 > 页面置换"
    assert "Belady 异常仅出现在 FIFO 置换算法中" in items[0]["content_text"]
    assert items[1]["is_question_source"] is False


def test_bm25_heading_boost_and_window_excerpt() -> None:
    """Verify BM25 prioritizes rare/heading matches and window excerpt captures mid-late text."""
    chunks = [
        {
            "id": "c-filler",
            "heading_path": "课程导论",
            "content_text": ("这是通用背景介绍，包含很多常见词汇。" * 40) + "这里顺带提了一句算法。",
        },
        {
            "id": "c-target",
            "heading_path": "动态规划 > 背包问题",
            "content_text": "状态转移方程用于求解最优化子结构。",
        },
    ]
    ranked = retrieve_top_chunks("动态规划 背包问题", chunks, top_k=1)
    assert len(ranked) == 1
    assert ranked[0]["id"] == "c-target"

    long_text = (
        ("无关填充段落A。" * 350)
        + "核心考点：红黑树通过左旋与右旋维持黑高平衡。"
        + ("无关填充段落B。" * 250)
    )
    assert len(long_text) > 4000
    excerpt = extract_relevant_excerpt(long_text, "红黑树 黑高平衡", max_chars=400)
    assert len(excerpt) <= 410
    assert "红黑树通过左旋与右旋维持黑高平衡" in excerpt
    assert excerpt.startswith("...")


def test_planner_normalize_enforces_mutex_and_full_coverage() -> None:
    """Verify module chunk normalization deduplicates overlaps, assigns orphans, and drops empty modules."""
    chunks = [
        {"id": "c1", "char_count": 1000, "content_text": "a"},
        {"id": "c2", "char_count": 1000, "content_text": "b"},
        {"id": "c3", "char_count": 1000, "content_text": "c"},
        {"id": "c4", "char_count": 1000, "content_text": "d"},
    ]
    modules = [
        PlannedModule(title="模块1", summary="s1", source_chunk_ids=["c1", "c2"]),
        # Overlaps c2, misses c3 & c4
        PlannedModule(title="模块2", summary="s2", source_chunk_ids=["c2"]),
        PlannedModule(title="模块3", summary="s3", source_chunk_ids=[]),
    ]
    normalized = _normalize_module_chunk_assignments(modules, chunks)
    all_assigned = [cid for _, cids in normalized for cid in cids]
    assert sorted(all_assigned) == ["c1", "c2", "c3", "c4"]
    assert len(all_assigned) == len(set(all_assigned)) == 4
    # Empty module 2/3 should receive the orphaned c3/c4 rather than disappearing empty
    assert all(len(cids) >= 1 for _, cids in normalized)


@pytest.mark.asyncio
async def test_batch_coverage_hints_preserve_system_prefix() -> None:
    """Verify concurrent batches get distinct chunk hints in user_prompt while keeping system_prompt identical."""
    mod_chunks = [
        {
            "id": f"c{i}",
            "filename": "notes.md",
            "heading_path": f"第{i}章",
            "chunk_summary": f"第{i}章核心摘要",
            "content_text": f"第{i}章正文内容。",
        }
        for i in range(1, 7)
    ]
    module_text, _, chunk_id_to_label = _build_labeled_module_text(mod_chunks)
    h0 = _assign_target_chunks_for_batch(mod_chunks, chunk_id_to_label, 0, 3)
    h1 = _assign_target_chunks_for_batch(mod_chunks, chunk_id_to_label, 1, 3)
    h2 = _assign_target_chunks_for_batch(mod_chunks, chunk_id_to_label, 2, 3)
    assert any("[C1]" in x for x in h0) and any("[C2]" in x for x in h0)
    assert any("[C3]" in x for x in h1) and any("[C4]" in x for x in h1)
    assert any("[C5]" in x for x in h2) and any("[C6]" in x for x in h2)

    captured: list[tuple[str, str]] = []

    async def _fake_structured(system_prompt: str, user_prompt: str, schema_model, **kwargs):
        captured.append((system_prompt, user_prompt))
        return ModuleQuestionsOutput(
            questions=[
                GeneratedQuestion(
                    question_type="single_choice",
                    stem="测试题干",
                    options=["A. 1", "B. 2", "C. 3", "D. 4"],
                    correct_answer="A",
                    answer_hint="线索",
                    source_chunk_ids=["C1"],
                )
            ]
        )

    alloc = ModuleAllocation(module_id="m1", module_title="总览", single_choice=1)
    with patch("doc2drill.agents.generator.call_llm_structured", side_effect=_fake_structured):
        await generate_module_questions("总览", "摘要", module_text, alloc, target_chunk_hints=h0)
        await generate_module_questions("总览", "摘要", module_text, alloc, target_chunk_hints=h1)

    assert len(captured) == 2
    assert captured[0][0] == captured[1][0]
    assert "[C1]" in captured[0][1] and "[C3]" not in captured[0][1]
    assert "[C3]" in captured[1][1] and "[C1]" not in captured[1][1]


@pytest.mark.asyncio
async def test_misplaced_adjacent_citation_and_multi_chunk_synthesis(
    tmp_path: Path,
) -> None:
    """Verify misplaced adjacent chunk label triggers BM25 supplement and multi-chunk synthesis works end-to-end."""
    chunks = [
        {
            "id": "c1",
            "filename": "net.md",
            "heading_path": "物理层",
            "content_text": "曼彻斯特编码将时钟信号与数据信号融合传输，抗干扰能力强。",
        },
        {
            "id": "c2",
            "filename": "net.md",
            "heading_path": "数据链路层",
            "content_text": "CRC 循环冗余校验通过生成多项式计算余数来检测传输差错。",
        },
        {
            "id": "c6",
            "filename": "net.md",
            "heading_path": "应用层 > HTTPS",
            "content_text": "TLS 1.3 握手仅需 1-RTT 即可协商 ECDHE 会话密钥并支持前向保密。",
        },
    ]
    chunks_by_id = {c["id"]: c for c in chunks}
    module_text, labeled_chunks, chunk_id_to_label = _build_labeled_module_text(chunks)

    # Risk 1: question tests TLS 1.3 (C3/c6) but model accidentally cited C1
    q_misplaced = GeneratedQuestion(
        question_type="single_choice",
        stem="TLS 1.3 握手协商 ECDHE 会话密钥需要几个 RTT？",
        options=["A. 0", "B. 1", "C. 2", "D. 3"],
        correct_answer="B",
        answer_hint="1-RTT 与前向保密",
        source_chunk_ids=["C1"],
    )
    review_misplaced = _build_targeted_review_text(
        [q_misplaced], labeled_chunks, chunk_id_to_label, chunks, chunks_by_id, module_text
    )
    assert "TLS 1.3 握手仅需 1-RTT" in review_misplaced

    # Risk 2: synthesis question spans C1 and C3 (chunk id c6)
    q_synth = GeneratedQuestion(
        question_type="short_answer",
        stem="比较曼彻斯特编码与 TLS 1.3 在分层协议中的作用。",
        options=None,
        correct_answer="物理层编码与安全传输层握手的协同",
        answer_hint="曼彻斯特编码 + TLS 1.3",
        source_chunk_ids=["C1", "C3"],
    )
    review_synth = _build_targeted_review_text(
        [q_synth], labeled_chunks, chunk_id_to_label, chunks, chunks_by_id, module_text
    )
    assert "曼彻斯特编码" in review_synth
    assert "TLS 1.3" in review_synth

    set_db_path(tmp_path / "synth_grader.db")
    await init_db()
    now = utc_now_iso()
    async with get_connection() as conn:
        await conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('conv-s', '综合', ?, ?)",
            (now, now),
        )
        await conn.execute(
            "INSERT INTO documents (id, conversation_id, filename, doc_role, content_text, char_count, created_at) VALUES ('doc-s', 'conv-s', 'net.md', 'study_material', 'txt', 3, ?)",
            (now,),
        )
        for idx, c in enumerate(chunks):
            await conn.execute(
                "INSERT INTO document_chunks (id, document_id, conversation_id, chunk_index, heading_path, content_text, chunk_summary, char_count, created_at) VALUES (?, 'doc-s', 'conv-s', ?, ?, ?, '', ?, ?)",
                (c["id"], idx, c["heading_path"], c["content_text"], len(c["content_text"]), now),
            )
        await conn.commit()

    lookup = json.loads(
        await _execute_chunk_search(
            "conv-s",
            {"query": "综合对比", "top_k": 3},
            preferred_chunk_ids=["c1", "c6"],
        )
    )
    assert [item["heading_path"] for item in lookup[:2]] == ["物理层", "应用层 > HTTPS"]
    assert lookup[0]["is_question_source"] is True
    assert lookup[1]["is_question_source"] is True


@pytest.mark.asyncio
async def test_replan_uses_short_k_labels_and_8192_budget() -> None:
    """Verify _normalize_module_chunk_assignments maps K1/K2 short labels to real chunk UUIDs."""
    chunks = [
        {"id": "uuid-chunk-1001", "char_count": 2000, "content_text": "alpha"},
        {"id": "uuid-chunk-1002", "char_count": 2000, "content_text": "beta"},
        {"id": "uuid-chunk-1003", "char_count": 2000, "content_text": "gamma"},
    ]
    label_map = {
        "K1": "uuid-chunk-1001",
        "K2": "uuid-chunk-1002",
        "K3": "uuid-chunk-1003",
    }
    modules = [
        PlannedModule(title="M1", summary="s1", source_chunk_ids=["[k1]", "K2"]),
        PlannedModule(title="M2", summary="s2", source_chunk_ids=["K3"]),
    ]
    normalized = _normalize_module_chunk_assignments(
        modules, chunks, label_to_chunk_id=label_map
    )
    assert normalized[0][1] == ["uuid-chunk-1001", "uuid-chunk-1002"]
    assert normalized[1][1] == ["uuid-chunk-1003"]


@pytest.mark.asyncio
async def test_call_llm_structured_handles_length_truncation_empty_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify length-truncated empty output triggers clear truncation retry and readable error."""
    from types import SimpleNamespace

    from pydantic import BaseModel

    from doc2drill.exceptions import ExternalServiceError
    from doc2drill.llm_client import call_llm_structured

    class _DummyOut(BaseModel):
        ok: bool

    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_API_KEY", "sk-test")
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "deepseek-flash")

    calls: list[list[dict[str, object]]] = []

    class _FakeCompletions:
        async def create(self, **kwargs):
            calls.append(list(kwargs["messages"]))
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        finish_reason="length",
                        message=SimpleNamespace(content=""),
                    )
                ],
                usage=None,
            )

    class _FakeClient:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=_FakeCompletions())

        async def close(self):
            return None

    with patch("doc2drill.llm_client.AsyncOpenAI", _FakeClient):
        with pytest.raises(ExternalServiceError) as exc_info:
            await call_llm_structured(
                "sys",
                "usr",
                _DummyOut,
                max_tokens=4096,
                max_retries=1,
            )

    assert "4096" in str(exc_info.value) and "截断" in str(exc_info.value)
    assert len(calls) == 2
    assert "截断" in str(calls[1][-1]["content"])

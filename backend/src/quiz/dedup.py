"""Lightweight text similarity for question deduplication and QA chunk retrieval."""

import math
import re
from collections import Counter
from typing import Any

EN_WORD_RE = re.compile(r"[a-z0-9]+")
ZH_CHAR_RE = re.compile(r"[\u4e00-\u9fff]+")


def _tokenize(text: str) -> Counter[str]:
    """Tokenize bilingual text into English words and Chinese bigrams."""
    lowered = text.lower()
    tokens: list[str] = EN_WORD_RE.findall(lowered)
    for zh_run in ZH_CHAR_RE.findall(lowered):
        if len(zh_run) == 1:
            tokens.append(zh_run)
        else:
            tokens.extend(zh_run[i : i + 2] for i in range(len(zh_run) - 1))
    return Counter(tokens)


def compute_similarity(text_a: str, text_b: str) -> float:
    """Compute cosine similarity between two texts in [0.0, 1.0]."""
    vec_a = _tokenize(text_a)
    vec_b = _tokenize(text_b)
    if not vec_a or not vec_b:
        return 0.0

    shared = set(vec_a.keys()) & set(vec_b.keys())
    if not shared:
        return 0.0

    dot = sum(vec_a[t] * vec_b[t] for t in shared)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def find_duplicate_indices(
    candidate_stems: list[str],
    existing_stems: list[str],
    threshold: float = 0.78,
) -> set[int]:
    """Identify indices of candidate stems that duplicate existing or earlier stems."""
    duplicates: set[int] = set()
    accepted_pool = list(existing_stems)

    for idx, stem in enumerate(candidate_stems):
        is_dup = any(
            compute_similarity(stem, existing) >= threshold
            for existing in accepted_pool
        )
        if is_dup:
            duplicates.add(idx)
        else:
            accepted_pool.append(stem)

    return duplicates


def retrieve_top_chunks(
    query: str, chunks: list[dict[str, Any]], top_k: int = 6
) -> list[dict[str, Any]]:
    """Rank document chunks using Okapi BM25 with heading boost and return top_k."""
    if len(chunks) <= top_k or not query.strip():
        return list(chunks[:top_k])

    query_tokens = _tokenize(query)
    if not query_tokens:
        return list(chunks[:top_k])

    k1 = 1.5
    b = 0.75
    n_docs = len(chunks)
    doc_tfs: list[dict[str, float]] = []
    doc_lens: list[int] = []
    df: Counter[str] = Counter()

    for chunk in chunks:
        heading_tokens = _tokenize(str(chunk.get("heading_path") or ""))
        body_tokens = _tokenize(str(chunk.get("content_text") or ""))
        combined_terms = set(heading_tokens.keys()) | set(body_tokens.keys())
        tf_map: dict[str, float] = {}
        for term in combined_terms:
            df[term] += 1
            tf_map[term] = float(body_tokens[term]) + 2.5 * float(
                heading_tokens[term]
            )
        doc_tfs.append(tf_map)
        doc_lens.append(sum(body_tokens.values()) + sum(heading_tokens.values()))

    avgdl = max(1.0, sum(doc_lens) / n_docs)
    scored: list[tuple[float, int, dict[str, Any]]] = []

    for idx, chunk in enumerate(chunks):
        tf_map = doc_tfs[idx]
        dl = doc_lens[idx]
        score = 0.0
        for term, q_weight in query_tokens.items():
            tf = tf_map.get(term, 0.0)
            if tf <= 0.0:
                continue
            doc_freq = df[term]
            idf = math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
            denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
            score += float(q_weight) * idf * (tf * (k1 + 1.0)) / max(1e-9, denom)
        scored.append((score, -idx, chunk))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:top_k]]


def extract_relevant_excerpt(text: str, query: str, max_chars: int = 1500) -> str:
    """Extract a window of at most max_chars centered on the densest query term hits."""
    if len(text) <= max_chars or max_chars <= 0:
        return text
    if not query.strip():
        return text[:max_chars]

    lowered_text = text.lower()
    terms: list[str] = []
    seen_terms: set[str] = set()
    for w in EN_WORD_RE.findall(query.lower()):
        if len(w) >= 2 and w not in seen_terms:
            seen_terms.add(w)
            terms.append(w)
    for zh_run in ZH_CHAR_RE.findall(query.lower()):
        if len(zh_run) >= 2:
            if zh_run not in seen_terms:
                seen_terms.add(zh_run)
                terms.append(zh_run)
            for i in range(len(zh_run) - 1):
                bg = zh_run[i : i + 2]
                if bg not in seen_terms:
                    seen_terms.add(bg)
                    terms.append(bg)

    if not terms:
        return text[:max_chars]

    hits: list[tuple[int, int]] = []
    for term_idx, term in enumerate(terms):
        start_pos = 0
        while True:
            found = lowered_text.find(term, start_pos)
            if found == -1:
                break
            hits.append((found, term_idx))
            start_pos = found + max(1, len(term))

    if not hits:
        return text[:max_chars]

    hits.sort(key=lambda item: item[0])
    left = 0
    term_counts: Counter[int] = Counter()
    best_score = (-1, -1, 0)
    best_span = (hits[0][0], hits[0][0])

    for right, (pos_r, term_id_r) in enumerate(hits):
        term_counts[term_id_r] += 1
        while pos_r - hits[left][0] >= max_chars:
            term_id_l = hits[left][1]
            term_counts[term_id_l] -= 1
            if term_counts[term_id_l] <= 0:
                del term_counts[term_id_l]
            left += 1
        unique_hits = len(term_counts)
        total_hits = right - left + 1
        score_key = (unique_hits, total_hits, -hits[left][0])
        if score_key > best_score:
            best_score = score_key
            best_span = (hits[left][0], pos_r)

    center = (best_span[0] + best_span[1]) // 2
    start = max(0, center - max_chars // 2)
    end = start + max_chars
    if end > len(text):
        end = len(text)
        start = max(0, end - max_chars)

    snippet = text[start:end]
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text) else ""
    return f"{prefix}{snippet}{suffix}"

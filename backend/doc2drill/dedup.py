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
    """Rank document chunks by similarity to query and return top_k."""
    if len(chunks) <= top_k:
        return chunks

    scored: list[tuple[float, dict[str, Any]]] = []
    for chunk in chunks:
        haystack = f"{chunk.get('heading_path', '')}\n{chunk.get('content_text', '')}"
        score = compute_similarity(query, haystack)
        scored.append((score, chunk))

    scored.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in scored[:top_k]]

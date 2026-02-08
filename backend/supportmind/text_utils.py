from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN_PATTERN = re.compile(r"[a-zA-Z0-9_/-]+")


def normalize_space(value: str) -> str:
    return " ".join((value or "").split())


def tokenize(value: str) -> list[str]:
    text = (value or "").lower()
    return [t for t in _TOKEN_PATTERN.findall(text) if len(t) > 1]


def term_frequencies(tokens: list[str]) -> Counter[str]:
    return Counter(tokens)


def cosine_like_overlap(
    query_terms: Counter[str],
    doc_terms: Counter[str],
    idf: dict[str, float],
) -> float:
    if not query_terms or not doc_terms:
        return 0.0

    numerator = 0.0
    query_norm = 0.0
    doc_norm = 0.0

    for term, q_tf in query_terms.items():
        weight = idf.get(term, 1.0)
        d_tf = doc_terms.get(term, 0)
        numerator += (q_tf * weight) * (d_tf * weight)
        query_norm += (q_tf * weight) ** 2

    for term, d_tf in doc_terms.items():
        weight = idf.get(term, 1.0)
        doc_norm += (d_tf * weight) ** 2

    if query_norm == 0.0 or doc_norm == 0.0:
        return 0.0

    return numerator / math.sqrt(query_norm * doc_norm)

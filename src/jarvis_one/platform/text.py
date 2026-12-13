"""
Small, dependency-free text utilities shared by research plugins.

These are deterministic string metrics (token F1 / Jaccard) used by the AVIS
verifier and the paper index. They are intentionally simple: no embeddings, no
network calls, reproducible results.
"""

from __future__ import annotations

import re
from collections import Counter

_WORD_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")

STOPWORDS = frozenset(
    """
    a an and are as at be been but by can could did do does for from had has have
    how i if in into is it its may might must no not of on or our should so than
    that the their them then there these they this to was we were what when where
    which who why will with would you your
    """.split()
)


def tokenize(text: str, *, keep_stopwords: bool = False) -> list[str]:
    """Lowercase word tokenisation with optional stopword removal."""
    tokens = _WORD_RE.findall((text or "").lower())
    if keep_stopwords:
        return tokens
    return [token for token in tokens if token not in STOPWORDS and len(token) > 1]


def token_counts(text: str) -> Counter[str]:
    return Counter(tokenize(text))


def jaccard_similarity(a: str, b: str) -> float:
    set_a, set_b = set(tokenize(a)), set(tokenize(b))
    if not set_a and not set_b:
        return 1.0
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def f1_overlap(a: str, b: str) -> float:
    """Token-level F1 between two strings (symmetric)."""
    set_a, set_b = set(tokenize(a)), set(tokenize(b))
    if not set_a and not set_b:
        return 1.0
    if not set_a or not set_b:
        return 0.0
    common = len(set_a & set_b)
    if common == 0:
        return 0.0
    precision = common / len(set_a)
    recall = common / len(set_b)
    return 2 * precision * recall / (precision + recall)


def text_similarity(a: str, b: str) -> float:
    """Blended lexical similarity in [0, 1].

    F1 rewards compact matches (good for short claims), Jaccard penalises
    length mismatches. Both are symmetric.
    """
    if not (a or "").strip() or not (b or "").strip():
        return 0.0
    if (a or "").strip().lower() == (b or "").strip().lower():
        return 1.0
    return 0.7 * f1_overlap(a, b) + 0.3 * jaccard_similarity(a, b)


def top_terms(text: str, limit: int = 200) -> dict[str, int]:
    """Return the most frequent content terms, capped for compact storage."""
    counts = token_counts(text)
    return dict(counts.most_common(limit))


def make_snippet(text: str, limit: int = 400) -> str:
    """Collapse whitespace and truncate to a short, stable snippet."""
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "…"

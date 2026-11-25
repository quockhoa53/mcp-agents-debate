"""Đếm từ và so sánh văn bản, có xử lý tiếng Việt.

Tiếng Việt viết mỗi âm tiết cách nhau bằng khoảng trắng, nên "hợp lý" được tính
là 2 từ. Đó là cách đếm "theo khoảng trắng" mà đặc tả yêu cầu; nó ổn định và dễ
đoán cho cả người lẫn agent. Văn bản được chuẩn hóa NFC trước khi đếm để chữ có
dấu gõ kiểu tổ hợp (NFD) không bị tách sai. Token chỉ gồm dấu câu (ví dụ "-", "…")
không được tính là từ.
"""

from __future__ import annotations

import re
import unicodedata

_SENTENCE_SPLIT = re.compile(r"[.!?…;]+|\n+")


def _normalize(text: str | None) -> str:
    return unicodedata.normalize("NFC", text or "")


def _is_word(token: str) -> bool:
    return any(ch.isalnum() for ch in token)


def tokens(text: str | None) -> list[str]:
    return [t for t in _normalize(text).split() if _is_word(t)]


def count_words(text: str | None) -> int:
    return len(tokens(text))


def sentence_count(text: str | None, min_words: int = 3) -> int:
    """Số câu có ít nhất `min_words` từ."""
    parts = _SENTENCE_SPLIT.split(_normalize(text))
    return sum(1 for p in parts if count_words(p) >= min_words)


def word_set(text: str | None) -> set[str]:
    out = set()
    for t in tokens(text):
        cleaned = "".join(ch for ch in t.lower() if ch.isalnum())
        if cleaned:
            out.add(cleaned)
    return out


def similarity(a: str | None, b: str | None) -> float:
    """Độ trùng lặp Jaccard giữa hai tập từ (0..1)."""
    sa, sb = word_set(a), word_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)

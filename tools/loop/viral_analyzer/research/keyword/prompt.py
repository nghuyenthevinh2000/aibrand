"""Language-aware prompt builders (EN / VI) for Keyword Research."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional


def resolve_language(language: Optional[str] = None) -> str:
    """Normalize user default language to 'en' or 'vi' (default 'vi')."""
    norm = str(language or "vi").strip().lower()
    if norm in ("en", "eng", "english") or norm.startswith("en-"):
        return "en"
    return "vi"


def build_expand_keyword_prompt(keyword: str, language: Optional[str] = None, count: int = 3) -> str:
    """Return EN or VI prompt: identify anchor word(s), then return `count` same-language terms."""
    if resolve_language(language) == "en":
        return (
            f'Expand the search keyword "{keyword}".\n'
            "Step 1: identify at least 2 core anchor words/concepts defining the domain (e.g. 'AI' + 'brand' in 'AI brand assistant', 'VinHome' + 'real estate' in 'VinHome real estate').\n"
            f"Step 2: return {count} concise search terms in the SAME language as the input keyword. "
            "Every term MUST keep at least 2 anchor words/concepts (or direct synonyms) and preserve the whole phrase meaning.\n"
            'Return ONLY valid JSON: {"anchor": "...", "keywords": ["kw1", "kw2", "kw3"]}.'
        )
    return (
        f'Mở rộng từ khoá tìm kiếm "{keyword}".\n'
        "Bước 1: xác định ít nhất 2 từ khoá neo (anchor) định nghĩa lĩnh vực cốt lõi (vd: 'AI' + 'thương hiệu' trong 'Trợ lý AI thương hiệu', 'VinHome' + 'bất động sản' trong 'bất động sản VinHome').\n"
        f"Bước 2: trả về {count} cụm từ tìm kiếm ngắn CÙNG ngôn ngữ với từ khoá gốc. "
        "Mọi cụm từ BẮT BUỘC giữ ít nhất 2 từ khoá neo (hoặc từ đồng nghĩa trực tiếp như 'trí tuệ nhân tạo' cho 'AI') và giữ trọn ý nghĩa gốc.\n"
        'CHỈ trả về JSON hợp lệ: {"anchor": "...", "keywords": ["kw1", "kw2", "kw3"]}.'
    )


def build_creator_relevance_prompt(
    keyword: str,
    items: List[Dict[str, Any]],
    language: Optional[str] = None,
) -> str:
    """Return EN or VI prompt for assessing creator relevance to the search keyword."""
    payload = json.dumps(items, ensure_ascii=False)
    if resolve_language(language) == "en":
        return (
            f'Assess how each creator relates to the search keyword "{keyword}" based on their profile and matched video titles.\n'
            "Return ONLY a JSON object mapping each `key` to "
            '{"relevance": "direct|adjacent|tangential|off_topic", "relevance_score": 0}.\n'
            f"Creators:\n{payload}"
        )
    return (
        f'Đánh giá mức độ liên quan của từng creator với từ khoá tìm kiếm "{keyword}" dựa trên hồ sơ và các tiêu đề video khớp.\n'
        "CHỈ trả về một JSON object ánh xạ mỗi `key` tới "
        '{"relevance": "direct|adjacent|tangential|off_topic", "relevance_score": 0}.\n'
        f"Creators:\n{payload}"
    )

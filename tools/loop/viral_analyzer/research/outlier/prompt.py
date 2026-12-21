"""Language-aware prompt builders (EN / VI) and Gemini Decisions criteria for Outlier Research."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional


def resolve_language(language: Optional[str] = None) -> str:
    """Normalize user default language to 'en' or 'vi' (default 'vi')."""
    norm = str(language or "vi").strip().lower()
    if norm in ("en", "eng", "english") or norm.startswith("en-"):
        return "en"
    return "vi"


EMOTIONAL_INTENSITY_CRITERIA: List[str] = [
    "Neutral, flat, emoji-only, spam, or no emotional charge.",
    "Mild reaction: polite remark, casual question, or light agreement/disagreement.",
    "Strong feeling: clear praise, sharp skepticism, personal conviction, or strong pushback.",
    "Visceral / explosive feeling: fierce defense, harsh mockery/attack, deep frustration, or ideological clash.",
]

CORE_EMOTION_CRITERIA: Dict[str, str] = {
    "Anger / Mockery": "Outrage, harsh criticism, sarcasm, mocking, insulting, or accusing of boasting ('nổ', 'xạo').",
    "Skepticism / Doubt": "Questioning claims, counter-arguments, nuanced pushback, or cynical wait-and-see.",
    "Admiration / Pride": "Praise, awe, defending the speaker, or national/personal pride.",
    "Agreement / Validation": "Strong agreement, feeling validated, or confirming the speaker's point.",
    "Neutral / Other": "Flat remark, simple question, emoji-only, spam, or off-topic.",
}

TREND_KEYWORD_CRITERIA: List[str] = [
    "Generic conversational filler, stopword phrase, profanity, or unsearchable fragment.",
    "Broad generic term (e.g. 'Việt Nam', 'công ty') too vague for Google Trends confirmation.",
    "Specific topic or concept people search on Google (e.g. 'bằng cấp', 'nhân tướng học', 'ChatGPT').",
    "Named person, brand, product, or breakout entity directly driving viral search interest (e.g. 'Phạm Hy Hiếu', 'Ngô Bảo Châu', 'Quảng nổ', 'Elon Musk').",
]


def _build_enriched_digest(report: Dict[str, Any]) -> str:
    """Format enriched outlier posts, emotion_matrix (Intensity x Frequency), and top comments."""
    enriched_posts = [
        p for p in (report.get("posts") or [])
        if p.get("intensity_summary") or p.get("emotion_matrix") or p.get("top_comments")
    ]
    blocks: List[str] = []
    for idx, post in enumerate(enriched_posts, 1):
        high_intensity = [
            {
                "emotion": c.get("emotion", ""),
                "intensity": c.get("emotional_intensity", 0),
                "likes": c.get("likes", 0),
                "replies": c.get("replies", 0),
                "text": str(c.get("text") or "")[:180],
            }
            for c in (post.get("high_intensity_comments") or [])[:8]
        ]
        blocks.append(json.dumps({
            "outlier_rank": idx,
            "url": post.get("url"),
            "views": post.get("views"),
            "outlier_ratio": post.get("outlier_ratio"),
            "duration_sec": post.get("duration_sec"),
            "transcript": str(post.get("transcript") or "")[:400],
            "intensity_summary": post.get("intensity_summary") or {},
            "emotion_matrix": post.get("emotion_matrix") or [],
            "main_subject": post.get("main_subject") or "",
            "rising_trends": post.get("rising_trends") or {},
            "autocomplete_suggestions": post.get("autocomplete_suggestions") or [],
            "high_intensity_comments": high_intensity,
        }, ensure_ascii=False))
    return "\n".join(blocks)


def build_outlier_insight_prompt(report: Dict[str, Any], language: Optional[str] = None) -> str:
    """Build a language-aware (VI / EN) prompt to synthesize Emotion Intensity x Frequency & rising search signals."""
    lang = resolve_language(language)
    profile = report.get("profile") or {}
    subjects = report.get("subjects") or []

    profile_summary = json.dumps({
        "name": profile.get("name"),
        "followers": profile.get("followers"),
        "baseline_median_views": profile.get("baseline_median_views"),
        "creation_date": profile.get("creation_date"),
    }, ensure_ascii=False)
    outliers_digest = _build_enriched_digest(report)

    if lang == "en":
        return (
            "You are a viral content strategist. Cross-match each outlier's **Emotion Intensity × Frequency** (from comments) "
            "with its **Rising Search Demand** (Google Trends Rising Topics/Queries + Autocomplete on the Main Subject) "
            "into a table-first **Next-Video Brief** (<= 100 words outside Markdown tables, no decorative diagrams).\n\n"
            f"Profile:\n{profile_summary}\n\n"
            f"Main Subjects: {json.dumps(subjects, ensure_ascii=False)}\n\n"
            f"Enriched Outliers:\n{outliers_digest}\n\n"
            "Output exactly 3 sections:\n"
            "1. **Outlier & Emotion Power Summary** (table): views, outlier ratio, avg intensity, top emotion, freq %, intensity.\n"
            "2. **Rising Search Signals** (table): signal type (`Rising Query` / `Rising Topic` / `Autocomplete`), query, growth/detail, matching comment emotion.\n"
            "3. **Next 3 Video Angles** (table): 3 concrete next-video hooks pairing a rising search query with the hottest comment emotion."
        )

    return (
        "Bạn là chuyên gia chiến lược nội dung viral. Hãy đối chiếu **Cường độ × Tần suất cảm xúc bình luận** "
        "với **Từ khóa đang tăng trưởng** (Google Trends Rising Topics/Queries + Autocomplete theo Chủ thể chính) "
        "thành một **Next-Video Brief** dạng bảng (tối đa 100 từ ngoài bảng Markdown, không vẽ sơ đồ).\n\n"
        f"Hồ sơ:\n{profile_summary}\n\n"
        f"Chủ thể chính: {json.dumps(subjects, ensure_ascii=False)}\n\n"
        f"Các bài Outlier đã phân tích sâu:\n{outliers_digest}\n\n"
        "Trả về đúng 3 phần:\n"
        "1. **Tóm tắt Outlier & Cảm xúc chủ đạo** (bảng): views, outlier ratio, cường độ TB, cảm xúc mạnh nhất, tần suất %, cường độ.\n"
        "2. **Tín hiệu tìm kiếm đang tăng** (bảng): loại (`Rising Query` / `Rising Topic` / `Autocomplete`), từ khóa, mức tăng, cảm xúc bình luận khớp.\n"
        "3. **3 Góc video tiếp theo** (bảng): 3 hook cụ thể ghép từ khóa đang tăng với cảm xúc nóng nhất từ bình luận."
    )

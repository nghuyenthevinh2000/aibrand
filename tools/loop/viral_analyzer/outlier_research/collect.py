"""Data acquisition for profile outliers: Facebook profile/reels/comments/transcript & Google Trends."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from loop.agent import decisions
from loop.viral_analyzer.glasser import run_glasser_json
from loop.viral_analyzer.normalize import parse_int
from loop.viral_analyzer.outlier_research.prompt import (
    CORE_EMOTION_CRITERIA,
    EMOTIONAL_INTENSITY_CRITERIA,
    TREND_KEYWORD_CRITERIA,
)


def _unwrap_output(data: Any) -> Dict[str, Any]:
    """Unwrap Glasser `--json` envelope or return raw provider dict."""
    if isinstance(data, dict) and isinstance(data.get("output"), dict) and "provider" in data:
        return data["output"]
    return data if isinstance(data, dict) else {}


def fetch_facebook_profile(url: str, cache_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Fetch and normalize a Facebook profile/page via ScrapeCreators."""
    data, _src, err = run_glasser_json(
        provider="scrapecreators",
        endpoint="/v1/facebook/profile",
        version=4,
        payload={"url": url},
        cache_dir=cache_dir,
        sub_action="outlier_profile",
        cache_sub_action="outlier_profile_cache",
    )
    if err is not None or data is None:
        return {"url": url, "error": str(err) if err else "no data"}
    out = _unwrap_output(data)
    return {
        "name": out.get("name") or "",
        "id": str(out.get("id") or ""),
        "url": out.get("url") or url,
        "category": out.get("category") or "",
        "followers": parse_int(out.get("followerCount") or out.get("followers")) or 0,
        "likes": parse_int(out.get("likeCount") or out.get("likes")) or 0,
        "talking_about": parse_int(out.get("talkingAboutCount")) or 0,
        "creation_date": out.get("creationDate") or "",
        "intro": out.get("pageIntro") or out.get("intro") or out.get("about") or "",
    }


def fetch_facebook_reels(
    url: str,
    cache_dir: Optional[Path] = None,
    max_pages: int = 5,
) -> List[Dict[str, Any]]:
    """Paginate Facebook profile reels via ScrapeCreators."""
    all_reels: List[Dict[str, Any]] = []
    seen_ids = set()
    cursor: Optional[str] = None
    next_page_id: Optional[str] = None

    for _page in range(max(1, max_pages)):
        payload: Dict[str, Any] = {"url": url}
        if cursor:
            payload["cursor"] = cursor
        if next_page_id:
            payload["next_page_id"] = next_page_id
        data, _src, err = run_glasser_json(
            provider="scrapecreators",
            endpoint="/v1/facebook/profile/reels",
            version=4,
            payload=payload,
            cache_dir=cache_dir,
            sub_action="outlier_profile_reels",
            cache_sub_action="outlier_profile_reels_cache",
        )
        if err is not None or data is None:
            break
        out = _unwrap_output(data)
        batch = out.get("reels") or out.get("data") or []
        added = 0
        for item in batch:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("id") or item.get("video_id") or item.get("url") or "")
            if rid and rid in seen_ids:
                continue
            if rid:
                seen_ids.add(rid)
            all_reels.append(item)
            added += 1
        cursor = out.get("cursor")
        next_page_id = out.get("next_page_id")
        if not batch or added == 0 or not cursor:
            break

    return all_reels


def normalize_comments(raw_comments: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Normalize, deduplicate, and heat-rank comments by `likes + 2 * replies`."""
    normalized: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str]] = set()

    for item in raw_comments:
        if not isinstance(item, dict):
            continue
        text = " ".join(str(item.get("text") or item.get("body") or item.get("comment") or "").split())
        if not text:
            continue
        raw_author = item.get("author")
        if isinstance(raw_author, dict):
            author = str(raw_author.get("name") or raw_author.get("id") or "unknown")
        else:
            author = str(raw_author or "unknown")
        dedup_key = (author.lower(), text)
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        likes = parse_int(item.get("reaction_count") or item.get("like_count") or item.get("likes")) or 0
        replies = parse_int(item.get("reply_count") or item.get("replies_count")) or 0
        heat_score = round(replies / max(likes, 1), 2)
        rank_score = likes + 2 * replies

        normalized.append({
            "author": author,
            "text": text,
            "likes": likes,
            "replies": replies,
            "heat_score": heat_score,
            "rank_score": rank_score,
            "created_at": item.get("created_at") or "",
        })

    normalized.sort(key=lambda c: (-c["rank_score"], -c["replies"], -c["likes"]))
    return normalized


def fetch_facebook_comments(
    url: str,
    cache_dir: Optional[Path] = None,
    max_pages: int = 10,
    max_comments: int = 100,
) -> List[Dict[str, Any]]:
    """Paginate Facebook post/reel comments up to `max_comments` and return heat-ranked results."""
    raw_all: List[Dict[str, Any]] = []
    cursor: Optional[str] = None

    for _page in range(max(1, max_pages)):
        if len(raw_all) >= max_comments:
            break
        payload: Dict[str, Any] = {"url": url}
        if cursor:
            payload["cursor"] = cursor
        data, _src, err = run_glasser_json(
            provider="scrapecreators",
            endpoint="/v1/facebook/post/comments",
            version=4,
            payload=payload,
            cache_dir=cache_dir,
            sub_action="outlier_comments",
            cache_sub_action="outlier_comments_cache",
        )
        if err is not None or data is None:
            break
        out = _unwrap_output(data)
        batch = out.get("comments") or out.get("data") or []
        if not batch:
            break
        raw_all.extend(batch)
        cursor = out.get("cursor")
        if not cursor or len(raw_all) >= max_comments:
            break

    return normalize_comments(raw_all)[:max_comments]


def fetch_facebook_transcript(url: str, cache_dir: Optional[Path] = None) -> str:
    """Fetch speech transcript for a Facebook video/reel via ScrapeCreators."""
    data, _src, err = run_glasser_json(
        provider="scrapecreators",
        endpoint="/v1/facebook/post/transcript",
        version=4,
        payload={"url": url},
        cache_dir=cache_dir,
        sub_action="outlier_transcript",
        cache_sub_action="outlier_transcript_cache",
    )
    if err is not None or data is None:
        return ""
    out = _unwrap_output(data)
    return str(out.get("transcript") or "").strip()


def summarize_trend_series(keyword: str, points: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Summarize Google Trends time-series points into `rising`, `peaked`, `steady`, or `flat`."""
    cleaned = [p for p in points if isinstance(p, dict) and p.get("value") is not None]
    if len(cleaned) > 1 and cleaned[-1].get("partial"):
        cleaned = cleaned[:-1]
    values = [float(p["value"]) for p in cleaned]
    if not values:
        return {
            "keyword": keyword,
            "latest": 0,
            "peak": 0,
            "prev_avg": 0.0,
            "points_count": 0,
            "trend_status": "flat",
        }

    latest = values[-1]
    peak = max(values)
    tail_len = max(1, len(values) // 5)
    prev_vals = values[:-tail_len] if len(values) > tail_len else values[:1]
    prev_avg = round(sum(prev_vals) / len(prev_vals), 2)

    if latest >= 20 and (prev_avg == 0 or latest >= prev_avg * 1.5):
        status = "rising"
    elif peak >= 50 and latest < peak * 0.5:
        status = "peaked"
    elif peak > 0:
        status = "steady"
    else:
        status = "flat"

    return {
        "keyword": keyword,
        "latest": round(latest, 1) if latest % 1 else int(latest),
        "peak": round(peak, 1) if peak % 1 else int(peak),
        "prev_avg": prev_avg,
        "points_count": len(values),
        "trend_status": status,
    }


def fetch_google_trends(
    keywords: Sequence[str],
    cache_dir: Optional[Path] = None,
    geo: str = "VN",
    timeframe: str = "3m",
) -> List[Dict[str, Any]]:
    """Fetch Google Trends interest-over-time for up to 5 keywords via AnyAPI."""
    kw_list = [
        re.sub(r"[,]+", " ", str(k)).strip()[:100]
        for k in keywords
        if len(re.sub(r"[,]+", " ", str(k)).strip()) >= 2
    ][:5]
    if not kw_list:
        return []
    data, _src, err = run_glasser_json(
        provider="anyapi",
        endpoint="/google.trends",
        version=1,
        payload={"keywords": kw_list, "geo": geo, "timeframe": timeframe},
        cache_dir=cache_dir,
        timeout=90.0,
        sub_action="outlier_google_trends",
        cache_sub_action="outlier_google_trends_cache",
    )
    if err is not None or data is None:
        return [{"keyword": kw, "trend_status": "error", "error": str(err)} for kw in kw_list]

    out = _unwrap_output(data)
    inner = out.get("data") if isinstance(out.get("data"), dict) else out
    series_list = inner.get("series") if isinstance(inner, dict) else None
    if not series_list:
        return [summarize_trend_series(kw, []) for kw in kw_list]

    results: List[Dict[str, Any]] = []
    for s in series_list:
        if not isinstance(s, dict):
            continue
        kw = str(s.get("keyword") or "")
        pts = s.get("points") or []
        summary = summarize_trend_series(kw, pts)
        summary["geo"] = geo
        summary["timeframe"] = timeframe
        results.append(summary)
    return results


_INTENSITY_TIERS: Tuple[Tuple[str, float, float], ...] = (
    ("Explosive (2.5-3.0)", 2.5, 3.01),
    ("Strong (1.5-2.5)", 1.5, 2.5),
    ("Mild (0.5-1.5)", 0.5, 1.5),
    ("Flat (0.0-0.5)", 0.0, 0.5),
)

def _extract_proper_phrases(text: str) -> List[str]:
    """Extract maximal 2-4 word capitalized phrases (handles all Vietnamese diacritics)."""
    phrases: List[str] = []
    run: List[str] = []

    def _flush() -> None:
        if len(run) >= 2:
            phrases.append(" ".join(run[:4]))
        run.clear()

    for raw in re.split(r"[\s,.;:!?()\[\]\"'“”/\\|]+", text):
        tok = raw.strip("-_")
        if tok and len(tok) >= 2 and tok[0].isupper() and any(ch.islower() for ch in tok[1:]):
            run.append(tok)
        else:
            _flush()
    _flush()
    return phrases


def extract_main_subject(
    context_texts: Sequence[str],
    *,
    timeout: float = 90.0,
    api_key: Optional[str] = None,
) -> str:
    """Extract the primary subject entity from video caption & transcript."""
    counts: Dict[str, Dict[str, Any]] = {}
    for idx, txt in enumerate(context_texts):
        # First item (title/caption) gets slight priority over transcript mentions.
        boost = 2 if idx == 0 else 1
        for phrase in _extract_proper_phrases(str(txt or "")):
            low = phrase.lower()
            entry = counts.setdefault(low, {"keyword": phrase, "mentions": 0, "score": 0})
            entry["mentions"] += 1
            entry["score"] += boost

    if not counts:
        return ""
    cands = sorted(counts.values(), key=lambda c: (-c["score"], -c["mentions"]))[:10]
    if len(cands) == 1:
        return cands[0]["keyword"]

    resolved_key = (api_key if api_key is not None else decisions.load_gemini_api_key()).strip()
    if not resolved_key:
        return cands[0]["keyword"]

    questions = {
        f"s_{i}": {
            "type": "score",
            "instructions": f"How likely is `candidates[{i}].keyword` to be the MAIN subject/person driving search interest for this video?",
            "criteria": TREND_KEYWORD_CRITERIA,
        }
        for i in range(len(cands))
    }
    try:
        answers = decisions.system_one(
            {"candidates": cands},
            questions,
            timeout=timeout,
            api_key=resolved_key,
        )
        scored = [
            (
                round(float(answers[f"s_{i}"].get("score", 0.0)), 2) if isinstance(answers.get(f"s_{i}"), dict) else 0.0,
                c["score"],
                c["mentions"],
                c["keyword"],
            )
            for i, c in enumerate(cands)
        ]
        scored.sort(reverse=True)
        return scored[0][3]
    except Exception:
        return cands[0]["keyword"]


def parse_rising_trends(raw_data: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Parse DataForSEO Google Trends explore/live topics & queries lists."""
    out = _unwrap_output(raw_data)
    rising_topics: List[Dict[str, Any]] = []
    rising_queries: List[Dict[str, Any]] = []
    top_queries: List[Dict[str, Any]] = []

    for task in (out.get("tasks") or []):
        if not isinstance(task, dict):
            continue
        for res in (task.get("result") or []):
            if not isinstance(res, dict):
                continue
            for item in (res.get("items") or []):
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                data = item.get("data") or {}
                if not isinstance(data, dict):
                    continue
                if itype == "google_trends_topics_list":
                    for t in (data.get("rising") or [])[:10]:
                        if isinstance(t, dict) and t.get("topic_title"):
                            rising_topics.append({
                                "title": str(t["topic_title"]),
                                "topic_type": str(t.get("topic_type") or ""),
                                "growth_pct": parse_int(t.get("value")) or 0,
                            })
                elif itype == "google_trends_queries_list":
                    for q in (data.get("rising") or [])[:10]:
                        if isinstance(q, dict) and q.get("query"):
                            rising_queries.append({
                                "query": str(q["query"]),
                                "growth_pct": parse_int(q.get("value")) or 0,
                            })
                    for q in (data.get("top") or [])[:10]:
                        if isinstance(q, dict) and q.get("query"):
                            top_queries.append({
                                "query": str(q["query"]),
                                "value": parse_int(q.get("value")) or 0,
                            })

    return {
        "rising_topics": rising_topics,
        "rising_queries": rising_queries,
        "top_queries": top_queries,
    }


def fetch_rising_trends(
    subject: str,
    cache_dir: Optional[Path] = None,
    *,
    location_name: str = "Vietnam",
    language_code: str = "vi",
    time_range: str = "past_90_days",
) -> Dict[str, List[Dict[str, Any]]]:
    """Fetch Google Trends rising topics & queries for a subject via DataForSEO."""
    cleaned = str(subject or "").strip()
    if not cleaned:
        return {"rising_topics": [], "rising_queries": [], "top_queries": []}
    data, _src, err = run_glasser_json(
        provider="dataforseo",
        endpoint="/v3/keywords_data/google_trends/explore/live",
        version=11,
        payload={
            "keywords": [cleaned],
            "location_name": location_name,
            "language_code": language_code,
            "time_range": time_range,
            "item_types": ["google_trends_topics_list", "google_trends_queries_list"],
        },
        cache_dir=cache_dir,
        timeout=120.0,
        sub_action="outlier_rising_trends",
        cache_sub_action="outlier_rising_trends_cache",
    )
    if err is not None or data is None:
        return {"rising_topics": [], "rising_queries": [], "top_queries": []}
    return parse_rising_trends(data)


def parse_autocomplete(raw_data: Any) -> List[str]:
    """Parse AnyAPI Google Autocomplete suggestions."""
    out = _unwrap_output(raw_data)
    inner = out.get("output") if isinstance(out.get("output"), dict) else out
    data = inner.get("data") if isinstance(inner.get("data"), dict) else {}
    suggestions = data.get("suggestions") or []
    return [
        str(s["value"]).strip()
        for s in suggestions
        if isinstance(s, dict) and str(s.get("value") or "").strip()
    ][:10]


def fetch_google_autocomplete(
    query: str,
    cache_dir: Optional[Path] = None,
    *,
    gl: str = "vn",
    hl: str = "vi",
) -> List[str]:
    """Fetch live Google Autocomplete suggestions for a subject via AnyAPI."""
    cleaned = str(query or "").strip()
    if not cleaned:
        return []
    data, _src, err = run_glasser_json(
        provider="anyapi",
        endpoint="/google.autocomplete",
        version=1,
        payload={"query": cleaned, "gl": gl, "hl": hl},
        cache_dir=cache_dir,
        timeout=65.0,
        sub_action="outlier_autocomplete",
        cache_sub_action="outlier_autocomplete_cache",
    )
    if err is not None or data is None:
        return []
    return parse_autocomplete(data)


def aggregate_intensity(scored_comments: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Aggregate scored comments into summary metrics + Emotion Intensity x Frequency matrix."""
    total = len(scored_comments)
    if total == 0:
        return {
            "total_scored": 0,
            "avg_intensity": 0.0,
            "top_emotion": "",
            "top_emotion_freq_pct": 0.0,
            "top_emotion_avg_intensity": 0.0,
            "strong_plus_pct": 0.0,
        }, []

    avg_intensity = round(sum(float(c.get("emotional_intensity") or 0.0) for c in scored_comments) / total, 2)
    strong_plus = sum(1 for c in scored_comments if float(c.get("emotional_intensity") or 0.0) >= 2.0)

    buckets: Dict[str, List[Dict[str, Any]]] = {}
    for c in scored_comments:
        emo = str(c.get("emotion") or "Neutral / Other")
        buckets.setdefault(emo, []).append(c)

    emotion_matrix: List[Dict[str, Any]] = []
    for emo, items in buckets.items():
        cnt = len(items)
        freq_pct = round(cnt / total * 100, 1)
        emo_avg = round(sum(float(c.get("emotional_intensity") or 0.0) for c in items) / cnt, 2)
        emo_peak = round(max(float(c.get("emotional_intensity") or 0.0) for c in items), 2)
        power_score = round(freq_pct * emo_avg / 10.0, 2)
        top_items = sorted(
            items,
            key=lambda c: (-float(c.get("emotional_intensity") or 0.0), -int(c.get("rank_score") or 0)),
        )[:2]
        emotion_matrix.append({
            "emotion": emo,
            "frequency_count": cnt,
            "frequency_pct": freq_pct,
            "avg_intensity": emo_avg,
            "peak_intensity": emo_peak,
            "power_score": power_score,
            "total_likes": sum(int(c.get("likes") or 0) for c in items),
            "total_replies": sum(int(c.get("replies") or 0) for c in items),
            "sample_quotes": [
                {
                    "text": q.get("text", ""),
                    "emotional_intensity": float(q.get("emotional_intensity") or 0.0),
                    "likes": int(q.get("likes") or 0),
                    "replies": int(q.get("replies") or 0),
                }
                for q in top_items
            ],
        })

    emotion_matrix.sort(key=lambda r: (-r["power_score"], -r["frequency_count"]))
    non_neutral = [r for r in emotion_matrix if r["emotion"] != "Neutral / Other"]
    top_row = non_neutral[0] if non_neutral else emotion_matrix[0]

    summary = {
        "total_scored": total,
        "avg_intensity": avg_intensity,
        "top_emotion": top_row["emotion"],
        "top_emotion_freq_pct": top_row["frequency_pct"],
        "top_emotion_avg_intensity": top_row["avg_intensity"],
        "strong_plus_pct": round(strong_plus / total * 100, 1),
    }
    return summary, emotion_matrix


def _score_intensity_chunk(
    chunk: Sequence[Dict[str, Any]],
    post_context: Dict[str, Any],
    api_key: str,
    timeout: float,
) -> List[Dict[str, Any]]:
    """Score one chunk of comments for intensity (0-3) + core emotion via Gemini Decisions."""
    state = {
        "post": post_context,
        "comments": [{"idx": i, "text": c.get("text", "")} for i, c in enumerate(chunk)],
    }
    questions: Dict[str, Dict[str, Any]] = {}
    for i in range(len(chunk)):
        questions[f"e_{i}"] = {
            "type": "score",
            "instructions": f"How emotionally intense (0=flat/neutral to 3=visceral/explosive) is `comments[{i}].text` given `post`?",
            "criteria": EMOTIONAL_INTENSITY_CRITERIA,
        }
        questions[f"m_{i}"] = {
            "type": "choice",
            "instructions": f"Which core emotion best describes `comments[{i}].text` given `post`?",
            "criteria": CORE_EMOTION_CRITERIA,
        }

    answers = decisions.system_one(state, questions, timeout=timeout, api_key=api_key)
    out: List[Dict[str, Any]] = []
    for i, c in enumerate(chunk):
        e_ans = answers.get(f"e_{i}")
        m_ans = answers.get(f"m_{i}")
        emo_score = round(float(e_ans.get("score", 0.0)), 2) if isinstance(e_ans, dict) else 0.0
        emotion = m_ans.get("choice", "Neutral / Other") if isinstance(m_ans, dict) else "Neutral / Other"
        emo_conf = round(float(m_ans.get("confidence", 0.0)), 3) if isinstance(m_ans, dict) else 0.0
        out.append({
            **c,
            "emotional_intensity": emo_score,
            "emotion": emotion,
            "emotion_confidence": emo_conf,
        })
    return out


def score_comment_intensity(
    comments: Sequence[Dict[str, Any]],
    post_context: Optional[Dict[str, Any]] = None,
    *,
    chunk_size: int = 10,
    timeout: float = 90.0,
    api_key: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    """Score comments on 0-3 emotional intensity + core emotion via Gemini Decisions."""
    if not comments:
        summary, matrix = aggregate_intensity([])
        return [], summary, matrix
    resolved_key = (api_key if api_key is not None else decisions.load_gemini_api_key()).strip()
    if not resolved_key:
        plain = [dict(c) for c in comments]
        summary, matrix = aggregate_intensity([])
        return plain, summary, matrix

    ctx = post_context or {}
    step = max(1, chunk_size)
    chunks = [comments[i:i + step] for i in range(0, len(comments), step)]
    scored: List[Dict[str, Any]] = []

    def _run_chunk(ch: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
        try:
            return _score_intensity_chunk(ch, ctx, resolved_key, timeout)
        except Exception:
            return [
                {**c, "emotional_intensity": 0.0, "emotion": "Neutral / Other", "emotion_confidence": 0.0}
                for c in ch
            ]

    if len(chunks) == 1:
        scored = _run_chunk(chunks[0])
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            for res in pool.map(_run_chunk, chunks):
                scored.extend(res)

    summary, matrix = aggregate_intensity(scored)
    return scored, summary, matrix

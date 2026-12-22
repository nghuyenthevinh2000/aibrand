"""MCP tool registrations for brand, channel, and reel analysis."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Dict, List, Optional
import uuid

from backend.mcp.server import MCPServer

logger = logging.getLogger(__name__)
WORKSPACE = Path(__file__).resolve().parents[2]
_SUPPORTED_PLATFORMS = {"facebook", "tiktok", "instagram", "youtube"}


def _mcp_run_dir(subdir: str) -> Path:
    root = Path(os.environ.get("AIBRAND_MCP_CACHE_DIR", str(Path(tempfile.gettempdir()) / "aibrand-mcp-runs")))
    run_dir = root / subdir
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def _normalize_channel_target(url: str) -> Dict[str, Any]:
    from loop.viral_analyzer.collect.platforms import detect_platform, is_reel_url, social_handle

    raw = str(url or "").strip()
    if not raw.lower().startswith(("http://", "https://")):
        raise ValueError(f"Invalid channel URL (must start with http:// or https://): {url!r}")
    if is_reel_url(raw):
        raise ValueError(f"Expected a channel/profile URL, got a single reel/video URL: {url!r}")
    handle, canon_url = social_handle(raw)
    canon_url = (canon_url or raw).strip()
    platform = detect_platform(canon_url)
    if platform not in _SUPPORTED_PLATFORMS:
        raise ValueError(f"Unsupported platform for URL: {url!r}")
    if is_reel_url(canon_url):
        raise ValueError(f"Expected a channel/profile URL, got a single reel/video URL: {url!r}")
    return {
        "url": canon_url,
        "handle": handle,
        "platform": platform,
        "name": handle,
        "category": "mcp",
    }


def _get_brand_profile(user_id: str = "default") -> Dict[str, Any]:
    from backend.user_profile import USER_PROFILE_STORE

    profile = USER_PROFILE_STORE.get_profile(user_id)
    return {
        "user_id": profile["user_id"],
        "language": profile["language"],
        "brand": profile["brand"],
    }


def _save_brand_profile(
    identity: Optional[str] = None,
    audience: Optional[str] = None,
    differentiator: Optional[str] = None,
    tone: Optional[str] = None,
    keywords: Optional[List[str]] = None,
    language: Optional[str] = None,
    user_id: str = "default",
) -> Dict[str, Any]:
    from backend.user_profile import USER_PROFILE_STORE

    brand_patch: Dict[str, Any] = {}
    for key, val in (
        ("identity", identity),
        ("audience", audience),
        ("differentiator", differentiator),
        ("tone", tone),
        ("keywords", keywords),
    ):
        if val is not None:
            brand_patch[key] = val
    payload: Dict[str, Any] = {}
    if brand_patch:
        payload["brand"] = brand_patch
    if language is not None:
        payload["language"] = language
    saved = USER_PROFILE_STORE.save_profile(user_id, payload)
    return {
        "user_id": saved["user_id"],
        "language": saved["language"],
        "brand": saved["brand"],
        "updated_at": saved["updated_at"],
    }


def _format_compact_views(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f}B"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _format_hashtag_research_reply(result: Dict[str, Any], language: str = "vi") -> str:
    lang = "en" if str(language or "").strip().lower().startswith("en") else "vi"
    hashtags = (result.get("hashtags") or [])[:12]
    hashtag_list = (result.get("hashtag_list") or [])[:12]
    if not hashtags:
        return (
            "Không tìm thấy hashtag phù hợp cho các từ khoá này."
            if lang == "vi"
            else "No relevant hashtags found for these keywords."
        )

    header = "| Hashtag | Tổng lượt xem |" if lang == "vi" else "| Hashtag | Combined Views |"
    intro = (
        f"Kết quả nghiên cứu hashtag viral cho **{', '.join(result.get('keywords') or [])}**:"
        if lang == "vi"
        else f"Viral hashtag research for **{', '.join(result.get('keywords') or [])}**:"
    )
    rows = [intro, "", header, "|---|---|"]
    for item in hashtags:
        tv = int(item.get("tiktok_views") or 0)
        ip = int(item.get("instagram_posts") or 0)
        if tv > 0 and ip > 0:
            views_str = f"{_format_compact_views(tv)} (+{_format_compact_views(ip)} IG posts)"
        elif tv > 0:
            views_str = _format_compact_views(tv)
        elif ip > 0:
            views_str = f"{_format_compact_views(ip)} IG posts"
        else:
            views_str = "0"
        rows.append(f"| {item['hashtag']} | {views_str} |")

    copy_label = "Hashtag sẵn sàng sao chép:" if lang == "vi" else "Ready to copy hashtags:"
    rows.extend(["", copy_label, " ".join(hashtag_list)])
    return "\n".join(rows)


def _analyze_brand_hashtags(
    keywords: List[str],
    language: str = "vi",
    user_id: Optional[str] = None,
    origin: Optional[str] = None,
) -> Dict[str, Any]:
    from backend.user_profile import normalize_brand_keywords
    from loop.viral_analyzer.research.hashtag import run_hashtag_research

    clean_keywords = normalize_brand_keywords(keywords, limit=3)
    if not clean_keywords:
        raise ValueError("keywords must be a non-empty list.")

    res = run_hashtag_research(
        clean_keywords,
        run_dir=Path(tempfile.gettempdir()) / "aibrand-hashtag-cache",
        limit=12,
    )
    hashtags = res.get("hashtags") or []
    hashtag_list = res.get("hashtag_list") or []
    out: Dict[str, Any] = {
        "reply": _format_hashtag_research_reply(res, language=language),
        "hashtags": hashtags,
        "hashtag_list": hashtag_list,
        "keywords": clean_keywords,
    }
    job_id = _persist_analysis_job(
        user_id,
        title=", ".join(clean_keywords),
        job_kind="hashtag",
        reels=hashtags,
        queries=[{"kind": "original", "text": kw} for kw in clean_keywords],
        hashtags=hashtags,
        hashtag_list=hashtag_list,
    )
    if job_id:
        result_url = _result_url(job_id, origin)
        lang = "en" if str(language or "").strip().lower().startswith("en") else "vi"
        link_line = (
            f"View saved analysis on AIBrand: {result_url}"
            if lang == "en"
            else f"Xem lịch sử phân tích trên AIBrand: {result_url}"
        )
        out["reply"] = f"{out['reply']}\n\n{link_line}"
        return {"job_id": job_id, "result_url": result_url, **out}
    return out


def _result_url(job_id: str, origin: Optional[str] = None) -> str:
    base = (origin or os.environ.get("APP_PUBLIC_URL") or "https://aibrand.zen-labs.link").rstrip("/")
    return f"{base}/?tab=analyzer&job_id={job_id}"


def _persist_analysis_job(
    user_id: Optional[str],
    title: str,
    job_kind: str,
    topics: Optional[List[Dict[str, Any]]] = None,
    reels: Optional[List[Dict[str, Any]]] = None,
    targets: Optional[List[Dict[str, Any]]] = None,
    pool_distribution: Optional[Dict[str, Any]] = None,
    source_breakdown: Optional[Dict[str, Any]] = None,
    queries: Optional[List[Any]] = None,
    creators: Optional[List[Dict[str, Any]]] = None,
    hashtags: Optional[List[Dict[str, Any]]] = None,
    hashtag_list: Optional[List[str]] = None,
    notice: Optional[str] = None,
) -> Optional[str]:
    if not user_id:
        return None
    try:
        from backend.store import JobStore, now_iso

        kind = job_kind if job_kind in {"profile", "reel", "keyword", "hashtag"} else "profile"
        clean_title = str(title or "").strip() or f"MCP {kind} analysis"
        slug = re.sub(r"[^a-z0-9]+", "-", clean_title.lower()).strip("-") or "mcp"
        target_list = [
            {"name": str(t.get("name") or t.get("handle") or ""), "url": str(t.get("url") or "")}
            for t in (targets or [])
            if isinstance(t, dict) and t.get("url")
        ]
        ts = now_iso()
        job_id = uuid.uuid4().hex[:12]
        sheet: Dict[str, Any] = {
            "name": clean_title,
            "slug": slug,
            "status": "completed",
            "targets": len(target_list),
            "target_list": target_list,
            "reels": len(reels or []),
            "pool_distribution": pool_distribution or {},
            "topics": topics or [],
            "error": None,
            "notice": notice,
            "started_at": ts,
            "finished_at": ts,
        }
        if source_breakdown:
            sheet["source_breakdown"] = source_breakdown
        if queries:
            sheet["queries"] = queries
        if creators:
            sheet["creators"] = creators
        if hashtags is not None:
            sheet["hashtags"] = hashtags
        if hashtag_list is not None:
            sheet["hashtag_list"] = hashtag_list
        job = {
            "id": job_id,
            "job_kind": kind,
            "client_id": "mcp",
            "user_id": user_id,
            "status": "completed",
            "filename": clean_title,
            "agent": "mcp",
            "options": {"source": "mcp"},
            "created_at": ts,
            "finished_at": ts,
            "current_sheet": None,
            "cancel_requested": False,
            "sheets": [sheet],
        }
        store = JobStore()
        store.put(job)
        store.log(job_id, f"Saved {kind} analysis via MCP: {clean_title}")
        return job_id
    except Exception:
        return None


def _search_brand_viral_content(
    keyword: str,
    queries: Optional[List[str]] = None,
    language: str = "vi",
    user_id: Optional[str] = None,
    origin: Optional[str] = None,
) -> Dict[str, Any]:
    from loop.viral_analyzer.research.creator_discovery import discover_creators_from_contents
    from loop.viral_analyzer.research.keyword.pipeline import run_viral_video_search

    clean_keyword = str(keyword or "").strip()
    if not clean_keyword and not queries:
        raise ValueError("keyword or queries is required.")
    run_dir = _mcp_run_dir("keyword_search")
    res = run_viral_video_search(
        keyword=clean_keyword,
        run_dir=run_dir,
        options={"language": language},
        queries=queries,
    )
    if "creators" not in res and res.get("reels"):
        cd_res = discover_creators_from_contents(
            res["reels"],
            clean_keyword,
            run_dir=run_dir,
            language=language,
        )
        res["creators"] = cd_res["creators"]
        res["reels"] = cd_res["reels"]
        res["total_creators"] = cd_res["total_creators"]
    job_id = _persist_analysis_job(
        user_id,
        title=clean_keyword or "Keyword search",
        job_kind="keyword",
        reels=res.get("reels"),
        source_breakdown=res.get("source_breakdown"),
        queries=res.get("queries"),
        creators=res.get("creators"),
        notice=res.get("notice"),
    )
    if job_id:
        return {"job_id": job_id, "result_url": _result_url(job_id, origin), **res}
    return res


def _list_saved_channels(user_id: str = "default", query: Optional[str] = None) -> Dict[str, Any]:
    from backend.social_profiles import PROFILE_STORE

    return {"topics": PROFILE_STORE.list_topics(user_id=user_id, query=query)}


def _analyze_channels(
    urls: List[str],
    window_hours: int = 48,
    max_videos: Optional[int] = None,
    transcribe: bool = False,
    analyze_structure: bool = False,
    user_id: Optional[str] = None,
    origin: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(urls, list) or not urls:
        raise ValueError("urls must be a non-empty list of channel URLs.")
    targets = [_normalize_channel_target(u) for u in urls]

    from loop.viral_analyzer.research.content_48h.pipeline import run_content_48h_research

    result = run_content_48h_research(
        targets=targets,
        run_dir=_mcp_run_dir("channel_research"),
        options={
            "window_hours": window_hours,
            "max_videos": max_videos,
            "transcribe": transcribe,
        },
    )
    reels = result.get("reels") or []
    response: Dict[str, Any] = {
        "targets": targets,
        "reel_count": len(reels),
        "reels": reels,
        "pool_distribution": result.get("pool_distribution") or {},
        "source_breakdown": result.get("source_breakdown") or {},
        "notice": result.get("notice"),
        "error": result.get("error"),
    }
    if analyze_structure and reels:
        from loop.viral_analyzer.research.video.pipeline import research_reels

        analyses, analysis_error = research_reels(reels=reels, sheet_name="MCP Channel Analysis")
        response["analyses"] = analyses
        response["analysis_error"] = analysis_error
    topics_for_job = response.get("analyses")
    if not topics_for_job and reels:
        try:
            from loop.viral_analyzer.research.video.pipeline import heuristic_video_analyses

            topics_for_job = heuristic_video_analyses("MCP Channel Analysis", reels)
        except Exception:
            topics_for_job = []
    job_id = _persist_analysis_job(
        user_id,
        title=", ".join(t["handle"] for t in targets[:3]) or "Channel analysis",
        job_kind="profile",
        targets=targets,
        reels=reels,
        pool_distribution=response["pool_distribution"],
        source_breakdown=response["source_breakdown"],
        topics=topics_for_job,
        notice=response.get("notice"),
    )
    if job_id:
        return {"job_id": job_id, "result_url": _result_url(job_id, origin), **response}
    return response


def _analyze_reel(
    reel_url: str,
    sheet_name: str = "MCP Reel Analysis",
    language: str = "vi",
    include_visuals: bool = False,
    agent_id: Optional[str] = None,
    user_id: Optional[str] = None,
    origin: Optional[str] = None,
) -> Dict[str, Any]:
    clean_url = str(reel_url or "").strip()
    if not clean_url:
        raise ValueError("reel_url is required.")

    from loop.viral_analyzer.research.video.pipeline import research_single_reel

    resolved_agent = agent_id
    if include_visuals and not resolved_agent:
        from backend.research_engine.research import configured_agent

        resolved_agent = configured_agent()["id"]

    res = research_single_reel(
        reel_url=clean_url,
        sheet_name=sheet_name,
        agent_id=resolved_agent,
        cwd=WORKSPACE if resolved_agent else None,
        language=language,
    )
    job_id = _persist_analysis_job(
        user_id,
        title=sheet_name,
        job_kind="reel",
        targets=[{"name": sheet_name, "url": res.get("reel_url") or clean_url}],
        reels=[res],
        topics=res.get("topics"),
    )
    if job_id:
        return {"job_id": job_id, "result_url": _result_url(job_id, origin), **res}
    return res


def _get_reel_transcript(
    reel_url: str,
    user_id: Optional[str] = None,
    origin: Optional[str] = None,
) -> Dict[str, Any]:
    clean_input = str(reel_url or "").strip()
    if not clean_input:
        raise ValueError("reel_url is required.")

    from loop.viral_analyzer.collect.platforms import (
        _is_short_redirect_url,
        canonicalize_reel_url,
        detect_platform,
        extract_video_id,
    )
    from loop.viral_analyzer.research.video.transcriber import fetch_reel_transcript

    canon_res = canonicalize_reel_url(clean_input)
    clean_url = canon_res[0] if canon_res else clean_input
    if canon_res:
        platform = canon_res[1]
    else:
        detected = detect_platform(clean_url)
        platform = detected if detected != "web" else "facebook"
    vid = extract_video_id(clean_url)
    transcript = fetch_reel_transcript(clean_url, video_id=vid)
    unresolved_short = _is_short_redirect_url(clean_url)
    if not transcript and not unresolved_short:
        from loop.viral_analyzer.research.video.collect import _download_reel_video
        from loop.viral_analyzer.research.video.pipeline import _transcribe_local_fallback

        video_path = _download_reel_video(clean_url, vid, logger.info)
        if video_path:
            try:
                transcript = _transcribe_local_fallback(video_path, vid, clean_url, logger.info)
            finally:
                try:
                    video_path.unlink()
                except OSError:
                    pass
    out: Dict[str, Any] = {
        "reel_url": clean_url,
        "video_id": vid,
        "platform": platform,
        "transcript": transcript or "",
    }
    if not unresolved_short:
        title = f"Reel {vid}" if vid else clean_url
        topic_obj: Dict[str, Any] = {
            "url": clean_url,
            "reel_url": clean_url,
            "video_id": vid or "",
            "platform": platform,
            "title": title,
            "transcript": transcript or "",
        }
        job_id = _persist_analysis_job(
            user_id,
            title=title,
            job_kind="reel",
            targets=[{"name": title, "url": clean_url}],
            reels=[topic_obj],
            topics=[topic_obj],
        )
        if job_id:
            out["job_id"] = job_id
            out["result_url"] = _result_url(job_id, origin)
    if unresolved_short:
        out["warning"] = "Could not resolve short link to a canonical video URL."
    return out


def _save_library_channels(
    topic_name: str,
    channels: List[Dict[str, Any]],
    user_id: str = "default",
) -> Dict[str, Any]:
    clean_topic = str(topic_name or "").strip()
    if not clean_topic:
        raise ValueError("topic_name is required.")
    if not isinstance(channels, list) or not channels:
        raise ValueError("channels must be a non-empty list.")

    from backend.social_profiles import PROFILE_STORE

    topic = PROFILE_STORE.upsert_topic(name=clean_topic, targets=channels, user_id=user_id)
    return {"ok": True, "user_id": user_id, "topic": topic}


def _save_reel(
    reel_url: str,
    topic: str = "mcp",
    title: Optional[str] = None,
    author_name: Optional[str] = None,
    platform: Optional[str] = None,
    user_id: str = "default",
) -> Dict[str, Any]:
    raw_url = str(reel_url or "").strip()
    if not raw_url:
        raise ValueError("reel_url is required.")

    from backend.db import tx
    from backend.store import now_iso
    from loop.viral_analyzer.collect.platforms import canonicalize_reel_url, detect_platform

    canon_res = canonicalize_reel_url(raw_url)
    clean_url = canon_res[0] if canon_res else raw_url
    resolved_platform = (platform or (canon_res[1] if canon_res else detect_platform(clean_url)) or "facebook").strip()
    clean_topic = str(topic or "").strip() or "mcp"
    sender_name = str(author_name or "").strip() or None
    message_text = str(title or "").strip() or None
    reel_id = f"sr_{uuid.uuid4().hex[:10]}"
    created_at = now_iso()

    with tx() as conn:
        conn.execute(
            """
            INSERT INTO saved_reels (id, user_id, reel_url, original_url, platform, share_type, sender_psid, sender_name, message_text, topic, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (user_id, reel_url) DO UPDATE SET
                sender_name = EXCLUDED.sender_name,
                message_text = EXCLUDED.message_text,
                topic = EXCLUDED.topic
            """,
            (reel_id, user_id, clean_url, raw_url, resolved_platform, "mcp", user_id, sender_name, message_text, clean_topic, created_at),
        )

    return {
        "ok": True,
        "reel": {
            "id": reel_id,
            "user_id": user_id,
            "reel_url": clean_url,
            "original_url": raw_url,
            "platform": resolved_platform,
            "topic": clean_topic,
            "sender_name": sender_name,
            "message_text": message_text,
            "created_at": created_at,
        },
    }


def register_analysis_tools(server: MCPServer) -> MCPServer:
    """Register brand, channel, and reel analysis tools on the given MCPServer."""
    server.register(
        name="get_brand_profile",
        description="Get the saved brand profile (identity, audience, differentiator, tone, keywords) for a user.",
        input_schema={
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "default": "default"},
            },
        },
        handler=_get_brand_profile,
    )
    server.register(
        name="save_brand_profile",
        description="Create or update a user's brand profile fields and on-brand keywords.",
        input_schema={
            "type": "object",
            "properties": {
                "identity": {"type": "string"},
                "audience": {"type": "string"},
                "differentiator": {"type": "string"},
                "tone": {"type": "string"},
                "keywords": {"type": "array", "items": {"type": "string"}},
                "language": {"type": "string", "enum": ["vi", "en"]},
                "user_id": {"type": "string", "default": "default"},
            },
        },
        handler=_save_brand_profile,
    )
    server.register(
        name="analyze_brand_hashtags",
        description=(
            "Research viral TikTok and Instagram hashtags for 1-3 brand keywords. "
            "Always include the returned result_url link in your reply when present so the user can view the saved analysis on AIBrand."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "keywords": {"type": "array", "items": {"type": "string"}},
                "language": {"type": "string", "default": "vi"},
            },
            "required": ["keywords"],
        },
        handler=_analyze_brand_hashtags,
    )
    server.register(
        name="search_brand_viral_content",
        description=(
            "Search cross-platform viral videos and creators for a brand keyword. "
            "Always include the returned result_url link in your reply so the user can view the saved analysis on AIBrand."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "keyword": {"type": "string"},
                "queries": {"type": "array", "items": {"type": "string"}},
                "language": {"type": "string", "default": "vi"},
            },
            "required": ["keyword"],
        },
        handler=_search_brand_viral_content,
    )
    server.register(
        name="list_saved_channels",
        description="List saved competitor channels grouped by topic from the profile store.",
        input_schema={
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "default": "default"},
                "query": {"type": "string"},
            },
        },
        handler=_list_saved_channels,
    )
    server.register(
        name="analyze_channels",
        description=(
            "Fetch and rank viral reels from one or more Facebook, TikTok, Instagram, or YouTube channel URLs. "
            "Always include the returned result_url link in your reply so the user can view the saved analysis on AIBrand."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "urls": {"type": "array", "items": {"type": "string"}},
                "window_hours": {"type": "integer", "default": 48},
                "max_videos": {"type": "integer"},
                "transcribe": {"type": "boolean", "default": False},
                "analyze_structure": {"type": "boolean", "default": False},
            },
            "required": ["urls"],
        },
        handler=_analyze_channels,
    )
    server.register(
        name="analyze_reel",
        description=(
            "Analyze a single Reel/short video URL: extract transcript, optional visual breakdown, structure, and replication prompt. "
            "Always include the returned result_url link in your reply so the user can view the saved analysis on AIBrand."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "reel_url": {"type": "string"},
                "sheet_name": {"type": "string", "default": "MCP Reel Analysis"},
                "language": {"type": "string", "default": "vi"},
                "include_visuals": {"type": "boolean", "default": False},
                "agent_id": {"type": "string"},
            },
            "required": ["reel_url"],
        },
        handler=_analyze_reel,
    )
    server.register(
        name="get_reel_transcript",
        description=(
            "Extract the transcript and metadata for a single Reel/short video URL. "
            "Always include the returned result_url link in your reply so the user can open the teleprompter and copy the full transcript on AIBrand."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "reel_url": {"type": "string"},
            },
            "required": ["reel_url"],
        },
        handler=_get_reel_transcript,
    )
    server.register(
        name="save_library_channels",
        description="Save one or more social channels into the user's library under a topic name.",
        input_schema={
            "type": "object",
            "properties": {
                "topic_name": {"type": "string"},
                "channels": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "url": {"type": "string"},
                            "name": {"type": "string"},
                        },
                        "required": ["url"],
                    },
                },
                "user_id": {"type": "string"},
            },
            "required": ["topic_name", "channels"],
        },
        handler=_save_library_channels,
    )
    server.register(
        name="save_reel",
        description="Save a Reel/video URL to the user's saved reels library.",
        input_schema={
            "type": "object",
            "properties": {
                "reel_url": {"type": "string"},
                "topic": {"type": "string", "default": "mcp"},
                "title": {"type": "string"},
                "author_name": {"type": "string"},
                "platform": {"type": "string"},
                "user_id": {"type": "string"},
            },
            "required": ["reel_url"],
        },
        handler=_save_reel,
    )
    return server


def build_server() -> MCPServer:
    return register_analysis_tools(MCPServer())

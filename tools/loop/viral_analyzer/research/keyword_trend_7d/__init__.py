"""7-day dual-platform (Google Trends + TikTok 7d) keyword validation (`keyword_trend_7d`)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import random
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote
import urllib.request

from loop.agent.agent import resolve_effective_agent_mode
from loop.agent.cloud import load_qwen_chat_config
from loop.viral_analyzer import glasser, runtime
from loop.viral_analyzer.research.contracts import (
    TIME_RANGES,
    TIME_RANGE_GOOGLE_TRENDS,
    TIME_RANGE_TIKTOK_DAYS,
    normalize_time_range,
)
from loop.viral_analyzer.research.keyword.collect import _run_agent_prompt
from loop.viral_analyzer.utils import parse_json_object

VALID_TIMEFRAMES = TIME_RANGES
VALID_ENGINES = ("both", "google", "tiktok")

TRENDS_PROVIDER = "anyapi"
TRENDS_ENDPOINT = "/google.trends"
TRENDS_VERSION = 1

TIKTOK_SEARCH_PROVIDER = "anyapi"
TIKTOK_SEARCH_ENDPOINT = "/tiktok.search_keyword"
TIKTOK_SEARCH_VERSION = 1

_VI_DIACRITICS_RE = re.compile(
    r"[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]",
    re.I,
)
_EN_REMIX_TEMPLATES = (
    "{b} free",
    "{b} app",
    "{b} online",
    "{b} maker",
    "{b} editor",
    "best {b}",
    "{b} tool",
    "{b} 2026",
    "{b} pro",
    "{b} shorts",
    "{b} reels",
    "{b} viral",
    "{b} ai",
    "{b} studio",
)
_VI_REMIX_TEMPLATES = (
    "tạo {b}",
    "làm {b}",
    "cách làm {b}",
    "app {b}",
    "web {b}",
    "{b} miễn phí",
    "hướng dẫn {b}",
    "review {b}",
    "top {b}",
    "{b} mới nhất",
    "{b} 2026",
    "{b} online",
    "{b} điện thoại",
    "{b} không logo",
)
_EXPLORATION_ANGLES = (
    "free tools & apps",
    "tutorials & how-to",
    "viral trends & short-form",
    "reviews & comparisons",
    "beginner workflows",
    "mobile & online",
    "business & monetization",
)


def _sanitize_trend_term(term: str) -> str:
    """Normalize whitespace, strip commas (AnyAPI ^[^,]+$), and cap at 100 chars."""
    cleaned = re.sub(r"\s+", " ", (term or "").replace(",", " ")).strip()[:100]
    return cleaned if len(cleaned) >= 2 else ""


def _default_geo(keyword: str, language: Optional[str]) -> str:
    return "VN"


def fetch_google_suggestions(
    keyword: str,
    *,
    language: str = "vi",
    timeout: float = 4.0,
) -> List[str]:
    """Fetch free Google Autocomplete suggestions as a zero-LLM expansion fallback."""
    term = _sanitize_trend_term(keyword)
    if not term:
        return []
    hl = "vi" if str(language or "").lower().startswith("vi") else "en"
    url = f"https://suggestqueries.google.com/complete/search?client=firefox&hl={hl}&q={quote(term)}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read(131_072).decode("utf-8"))
        raw_items = payload[1] if isinstance(payload, list) and len(payload) > 1 and isinstance(payload[1], list) else []
    except Exception:
        return []
    out: List[str] = []
    seen = {term.lower()}
    for item in raw_items:
        s = _sanitize_trend_term(str(item or ""))
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
            if len(out) >= 6:
                break
    return out


def fetch_google_trends(
    keywords: List[str],
    *,
    geo: str = "VN",
    timeframe: str = "7d",
    cache_dir: Optional[Path] = None,
    task_id: Optional[str] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str]]:
    """Fetch Google Trends interest-over-time series for up to 5 keywords."""
    tf = normalize_time_range(timeframe, "7d")
    gt_tf = TIME_RANGE_GOOGLE_TRENDS[tf]
    batch: List[str] = []
    seen = set()
    for kw in keywords:
        s = _sanitize_trend_term(kw)
        if s and s.lower() not in seen:
            seen.add(s.lower())
            batch.append(s)
            if len(batch) >= 5:
                break
    if not batch:
        return [], None, "no_valid_keywords"

    payload: Dict[str, Any] = {"keywords": batch, "timeframe": gt_tf}
    if geo:
        payload["geo"] = geo

    runner = glasser_fn or glasser.run_glasser_json
    data, source, err = runner(
        TRENDS_PROVIDER,
        TRENDS_ENDPOINT,
        TRENDS_VERSION,
        payload,
        cache_dir,
        task_id=task_id,
        timeout=90.0,
        sub_action="keyword_trend_7d",
        cache_sub_action="keyword_trend_7d_cache",
        ctx=ctx,
    )
    if err is not None:
        return [], source, str(err)
    if not isinstance(data, dict):
        return [], source, None

    out = data.get("output") if isinstance(data.get("output"), dict) else data
    if out.get("found") is False:
        return [], source, None
    inner = out.get("data") if isinstance(out.get("data"), dict) else out
    series = inner.get("series") if isinstance(inner, dict) else None
    return (series if isinstance(series, list) else []), source, None


def score_trend_series(
    keyword: str,
    points: List[Dict[str, Any]],
    *,
    scale: float = 1.0,
) -> Dict[str, Any]:
    """Score a Google Trends time series (0-100) for volume, momentum, and consistency."""
    pts = [p for p in (points or []) if isinstance(p, dict)]
    if len(pts) > 1 and pts[-1].get("partial"):
        pts = pts[:-1]
    values = [max(0.0, float(p.get("value") or 0) * scale) for p in pts]
    if not values or max(values) <= 0.0:
        return {
            "keyword": keyword,
            "trend_score": 0.0,
            "recent_mean": 0.0,
            "baseline_mean": 0.0,
            "mean": 0.0,
            "peak": 0.0,
            "momentum": 0.0,
            "nonzero_ratio": 0.0,
            "status": "dead",
            "points_count": len(values),
        }

    tail = max(1, len(values) // 4)
    recent = values[-tail:]
    baseline = values[:-tail] if len(values) > tail else recent
    recent_mean = sum(recent) / len(recent)
    baseline_mean = sum(baseline) / len(baseline)
    mean = sum(values) / len(values)
    peak = max(values)
    nonzero_ratio = sum(1 for v in values if v > 0.0) / len(values)

    momentum = (recent_mean - baseline_mean) / max(baseline_mean, 10.0)
    volume = 0.6 * recent_mean + 0.4 * mean
    growth_mult = max(0.6, min(1.5, 1.0 + 0.4 * momentum))
    consistency = 0.5 + 0.5 * nonzero_ratio
    trend_score = round(min(100.0, volume * growth_mult * consistency), 2)

    if momentum >= 0.2 and recent_mean >= 5.0:
        status = "rising"
    elif momentum <= -0.35:
        status = "declining"
    elif trend_score < 10.0 or recent_mean < 5.0:
        status = "low"
    else:
        status = "steady"

    return {
        "keyword": keyword,
        "trend_score": trend_score,
        "recent_mean": round(recent_mean, 2),
        "baseline_mean": round(baseline_mean, 2),
        "mean": round(mean, 2),
        "peak": round(peak, 2),
        "momentum": round(momentum, 3),
        "nonzero_ratio": round(nonzero_ratio, 3),
        "status": status,
        "points_count": len(values),
    }


def score_tiktok_7d(keyword: str, videos: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Score TikTok 7-day search velocity from videos posted in the past 7 days."""
    vids = [v for v in (videos or []) if isinstance(v, dict)]
    if not vids:
        return {
            "keyword": keyword,
            "trend_score": 0.0,
            "recent_mean": 0.0,
            "baseline_mean": 0.0,
            "mean": 0.0,
            "peak": 0.0,
            "momentum": 0.0,
            "nonzero_ratio": 0.0,
            "status": "dead",
            "points_count": 0,
            "videos_7d": 0,
            "median_views": 0,
            "max_views": 0,
        }
    views_list = sorted(max(0, int(v.get("views") or 0)) for v in vids)
    count = len(views_list)
    median_views = views_list[count // 2]
    max_views = views_list[-1]
    median_part = min(60.0, max(0.0, (math.log10(max(1, median_views)) - 2.0) * 15.0))
    max_part = min(25.0, max(0.0, (math.log10(max(1, max_views)) - 3.0) * 8.33))
    count_part = min(15.0, count * 1.5)
    trend_score = round(min(100.0, median_part + max_part + count_part), 2)
    recent_mean = round(min(100.0, median_part + max_part), 2)

    if median_views >= 50_000 or max_views >= 500_000:
        status = "rising"
    elif trend_score >= 15.0:
        status = "steady"
    elif trend_score > 0.0:
        status = "low"
    else:
        status = "dead"

    return {
        "keyword": keyword,
        "trend_score": trend_score,
        "recent_mean": recent_mean,
        "baseline_mean": 0.0,
        "mean": trend_score,
        "peak": float(max_views),
        "momentum": 0.0,
        "nonzero_ratio": 1.0,
        "status": status,
        "points_count": count,
        "videos_7d": count,
        "median_views": median_views,
        "max_views": max_views,
    }


def fetch_tiktok_7d_batch(
    keywords: List[str],
    *,
    timeframe: str = "7d",
    cache_dir: Optional[Path] = None,
    task_id: Optional[str] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    ctx: Optional[runtime.EngineContext] = None,
) -> Tuple[Dict[str, Dict[str, Any]], List[Optional[str]], List[str]]:
    """Query AnyAPI `/tiktok.search_keyword` (`datePosted=7`) concurrently for a batch of keywords."""
    days = TIME_RANGE_TIKTOK_DAYS[normalize_time_range(timeframe, "7d")]
    runner = glasser_fn or glasser.run_glasser_json

    def _one(kw: str) -> Tuple[str, Dict[str, Any], Optional[str], Optional[str]]:
        payload = {"query": kw, "datePosted": days, "sortBy": "relevance"}
        data, src, err = runner(
            TIKTOK_SEARCH_PROVIDER,
            TIKTOK_SEARCH_ENDPOINT,
            TIKTOK_SEARCH_VERSION,
            payload,
            cache_dir,
            task_id=task_id,
            timeout=60.0,
            sub_action="keyword_trend_7d",
            cache_sub_action="keyword_trend_7d_cache",
            ctx=ctx,
        )
        if err is not None:
            return kw, score_tiktok_7d(kw, []), src, str(err)
        videos: List[Dict[str, Any]] = []
        if isinstance(data, dict):
            out = data.get("output") if isinstance(data.get("output"), dict) else data
            inner = out.get("data") if isinstance(out.get("data"), dict) else {}
            if isinstance(inner.get("videos"), list):
                videos = inner["videos"]
        return kw, score_tiktok_7d(kw, videos), src, None

    records: Dict[str, Dict[str, Any]] = {}
    sources: List[Optional[str]] = []
    errors: List[str] = []
    with ThreadPoolExecutor(max_workers=min(5, max(1, len(keywords)))) as pool:
        for kw, rec, src, err in pool.map(_one, keywords):
            records[kw.lower()] = rec
            sources.append(src)
            if err:
                errors.append(err)
    return records, sources, errors


def _fetch_trends_anchored_group(
    anchor: str,
    others: List[str],
    *,
    geo: str,
    timeframe: str,
    cache_dir: Optional[Path],
    task_id: Optional[str],
    glasser_fn: Optional[Callable[..., Any]],
    ctx: Optional[runtime.EngineContext],
) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[str, float], List[Optional[str]], List[str]]:
    """Query `anchor` + `others` in concurrent <=5-term batches calibrated to Batch 1's anchor."""
    batches: List[List[str]] = [[anchor] + others[i : i + 4] for i in range(0, len(others), 4)] or [[anchor]]
    results: List[Tuple[List[Dict[str, Any]], Optional[str], Optional[str]]] = []
    if len(batches) == 1:
        results.append(
            fetch_google_trends(
                batches[0],
                geo=geo,
                timeframe=timeframe,
                cache_dir=cache_dir,
                task_id=task_id,
                glasser_fn=glasser_fn,
                ctx=ctx,
            )
        )
    else:
        with ThreadPoolExecutor(max_workers=min(3, len(batches))) as pool:
            futs = [
                pool.submit(
                    fetch_google_trends,
                    b,
                    geo=geo,
                    timeframe=timeframe,
                    cache_dir=cache_dir,
                    task_id=task_id,
                    glasser_fn=glasser_fn,
                    ctx=ctx,
                )
                for b in batches
            ]
            results = [f.result() for f in futs]

    points_by_key: Dict[str, List[Dict[str, Any]]] = {}
    scale_by_key: Dict[str, float] = {}
    sources: List[Optional[str]] = []
    errors: List[str] = []
    anchor_key = anchor.lower()
    batch1_anchor_mean: Optional[float] = None

    for idx, (batch, (series, src, err)) in enumerate(zip(batches, results)):
        sources.append(src)
        if err:
            errors.append(err)
        by_kw = {
            str(s.get("keyword") or "").strip().lower(): s.get("points") or []
            for s in series
            if isinstance(s, dict) and s.get("keyword")
        }
        anchor_pts = by_kw.get(anchor_key, [])
        anchor_mean = score_trend_series(anchor, anchor_pts, scale=1.0)["mean"] if anchor_pts else 0.0
        if idx == 0:
            batch1_anchor_mean = anchor_mean
            batch_scale = 1.0
        elif batch1_anchor_mean and anchor_mean > 0.0:
            batch_scale = batch1_anchor_mean / anchor_mean
        else:
            batch_scale = 1.0

        for term in batch:
            k = term.lower()
            if idx > 0 and k == anchor_key and k in points_by_key:
                continue
            points_by_key[k] = by_kw.get(k, [])
            scale_by_key[k] = batch_scale

    return points_by_key, scale_by_key, sources, errors


def _resolve_llm_mode(agent_id: Optional[str], agent_mode: Optional[str]) -> Optional[str]:
    """Select LLM backend: explicit `agent_mode`, `acp` if `agent_id`, host default, or Qwen Cloud."""
    if agent_mode:
        return agent_mode
    if agent_id:
        return "acp"
    eff = resolve_effective_agent_mode(None, None)
    if eff:
        return eff
    cfg = load_qwen_chat_config()
    if cfg.get("QWEN_API_KEY") and cfg.get("QWEN_OPENAI_COMPATIBLE_ENDPOINT"):
        return "cloud"
    return None


def _expand_round1_llm(
    seed: str,
    needed: int,
    *,
    language: str,
    geo: str,
    agent_id: Optional[str],
    model: Optional[str],
    agent_mode: Optional[str],
    cwd: Path,
    log: Callable[[str], None],
    ctx: Optional[runtime.EngineContext],
) -> List[str]:
    """Ask the LLM for `needed` diverse, randomized search queries for Round 1."""
    angles = random.sample(_EXPLORATION_ANGLES, k=min(3, len(_EXPLORATION_ANGLES)))
    bilingual_note = (
        "Geo is VN: output a natural mix of concise Vietnamese queries people in Vietnam actually type on Google/TikTok "
        "(e.g. 'tạo video ai', 'làm video ai', 'app tạo video ai') and short 2-4 word English terms."
        if str(geo).upper() == "VN"
        else "Keep every query concise (2-4 words) and natural for search."
    )
    prompt = (
        f'Generate {needed} distinct, real-world search queries related to "{seed}" '
        f"(language: {language}, geo: {geo}).\n"
        f"Explore these angles: {', '.join(angles)}.\n"
        f"{bilingual_note}\n"
        "Avoid 5+ word long-tail phrases.\n"
        f'Return ONLY valid JSON: {{"keywords": ["k1", ...]}} with {needed} distinct terms.'
    )
    try:
        raw = _run_agent_prompt(
            prompt,
            agent_id=agent_id,
            model=model,
            cwd=cwd,
            log=log,
            ctx=ctx,
            timeout_sec=60.0,
            mode=agent_mode,
        )
        parsed = parse_json_object(raw)
        if parsed and isinstance(parsed.get("keywords"), list):
            out = [_sanitize_trend_term(str(x)) for x in parsed["keywords"] if _sanitize_trend_term(str(x))]
            random.shuffle(out)
            return out
    except Exception:
        pass
    return []


def _remix_survivors(
    seed: str,
    survivors: List[str],
    weak: List[str],
    needed: int,
    *,
    language: str,
    geo: str,
    agent_id: Optional[str],
    model: Optional[str],
    agent_mode: Optional[str],
    cwd: Path,
    log: Callable[[str], None],
    ctx: Optional[runtime.EngineContext],
) -> List[str]:
    """Ask the LLM for `needed` fresh, randomized remix variations built from Round 1 survivors."""
    angles = random.sample(_EXPLORATION_ANGLES, k=min(3, len(_EXPLORATION_ANGLES)))
    bilingual_note = (
        "Geo is VN: output a mix of concise Vietnamese search phrases (e.g. 'tạo video ai', 'làm video ai') "
        "and short English terms, strictly 2-4 words each."
        if str(geo).upper() == "VN"
        else "Keep every phrase strictly 2-4 words."
    )
    prompt = (
        f'Generate {needed} fresh search variations by remixing these surviving keywords for "{seed}" '
        f"(language: {language}, geo: {geo}).\n"
        f"Explore these angles: {', '.join(angles)}.\n"
        f"{bilingual_note}\n"
        f"Surviving keywords to remix/combine: {json.dumps(survivors, ensure_ascii=False)}.\n"
        f"Weak/dead terms to avoid: {json.dumps(weak, ensure_ascii=False)}.\n"
        f'Return ONLY valid JSON: {{"keywords": ["k1", ...]}} with {needed} distinct concise terms.'
    )
    try:
        raw = _run_agent_prompt(
            prompt,
            agent_id=agent_id,
            model=model,
            cwd=cwd,
            log=log,
            ctx=ctx,
            timeout_sec=60.0,
            mode=agent_mode,
        )
        parsed = parse_json_object(raw)
        if parsed and isinstance(parsed.get("keywords"), list):
            out = [_sanitize_trend_term(str(x)) for x in parsed["keywords"] if _sanitize_trend_term(str(x))]
            random.shuffle(out)
            return out
    except Exception:
        pass
    return []


def _top_up_candidates(
    bases: List[str],
    needed: int,
    *,
    tested_keys: set[str],
    language: str,
    geo: str,
    suggest_fn: Callable[..., List[str]],
) -> List[str]:
    """Fill up to `needed` untested candidates via parallel Google Autocomplete then shuffled template remixes."""
    out: List[str] = []
    seen = set(tested_keys)

    def _add(term: str) -> bool:
        clean = _sanitize_trend_term(term)
        if not clean:
            return False
        k = clean.lower()
        if k in seen:
            return False
        seen.add(k)
        out.append(clean)
        return len(out) >= needed

    is_vn = str(geo).upper() == "VN"
    langs = ["vi", "en"] if (is_vn and not str(language).lower().startswith("vi")) else [language]
    tasks = [(b, hl) for b in bases[:4] if b for hl in langs]

    raw_suggestions: List[str] = []
    if tasks:
        with ThreadPoolExecutor(max_workers=min(6, len(tasks))) as pool:
            futs = [pool.submit(suggest_fn, b, language=hl) for b, hl in tasks]
            for fut in futs:
                try:
                    raw_suggestions.extend(fut.result() or [])
                except Exception:
                    pass

    short_sug = [s for s in raw_suggestions if len(s.split()) <= 4]
    long_sug = [s for s in raw_suggestions if len(s.split()) > 4]
    random.shuffle(short_sug)
    random.shuffle(long_sug)
    for s in short_sug + long_sug:
        if _add(s):
            return out

    if is_vn:
        templates = list(_VI_REMIX_TEMPLATES) + list(_EN_REMIX_TEMPLATES)
    elif str(language).lower().startswith("vi"):
        templates = list(_VI_REMIX_TEMPLATES)
    else:
        templates = list(_EN_REMIX_TEMPLATES)

    pool_terms = [tmpl.format(b=base) for tmpl in templates for base in bases if base]
    random.shuffle(pool_terms)
    for candidate in pool_terms:
        if _add(candidate):
            return out
    return out


def _platform_snapshot(rec: Dict[str, Any], *, passing: bool) -> Dict[str, Any]:
    """Extract per-platform performance fields for a single evaluated keyword."""
    fields = (
        "trend_score",
        "status",
        "recent_mean",
        "baseline_mean",
        "mean",
        "peak",
        "momentum",
        "nonzero_ratio",
        "videos_7d",
        "median_views",
        "max_views",
    )
    snap = {fld: rec[fld] for fld in fields if fld in rec}
    snap["passing"] = passing
    return snap


def run_keyword_trend_7d(
    keyword: str,
    *,
    run_dir: Optional[Path] = None,
    geo: Optional[str] = None,
    timeframe: str = "7d",
    engine: str = "both",
    max_rounds: int = 2,
    candidates_per_round: int = 10,
    top_k: int = 3,
    min_score: float = 10.0,
    min_recent: float = 5.0,
    language: Optional[str] = None,
    agent_id: Optional[str] = None,
    model: Optional[str] = None,
    agent_mode: Optional[str] = None,
    candidates: Optional[List[str]] = None,
    save_run: bool = True,
    task_id: Optional[str] = None,
    glasser_fn: Optional[Callable[..., Any]] = None,
    suggest_fn: Optional[Callable[..., List[str]]] = None,
    ctx: Optional[runtime.EngineContext] = None,
    log: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Run 2-round randomized expand <-> 7d Google+TikTok validation with per-platform performance."""
    t_start = time.monotonic()
    _log = log or (lambda _msg: None)
    seed = _sanitize_trend_term(keyword)
    per_round = max(2, int(candidates_per_round))
    eng = engine if engine in VALID_ENGINES else "both"
    if not seed:
        return {
            "ok": False,
            "seed_keyword": keyword,
            "geo": geo or "VN",
            "timeframe": timeframe,
            "engine": eng,
            "rounds_run": 0,
            "candidates_per_round": per_round,
            "llm_mode": None,
            "llm_generated_count": 0,
            "rounds_detail": [],
            "trendy_keywords": [],
            "trendy_by_platform": {},
            "queries": [],
            "evaluated": [],
            "rejected": [],
            "fallback_used": False,
            "source_breakdown": {},
            "timings_ms": {"expand_ms": 0.0, "trends_ms": 0.0, "total_ms": 0.0},
            "errors": ["empty_or_invalid_keyword"],
        }

    lang = (language or ("vi" if _VI_DIACRITICS_RE.search(seed) else "en")).strip().lower()
    resolved_geo = geo or _default_geo(seed, lang)
    tf = normalize_time_range(timeframe, "7d")
    work_dir = Path(run_dir) if run_dir else Path("local/research_db/keyword_trend_7d")
    cache_dir = None  # Intentionally disabled so every run explores fresh candidates and live trends.
    suggest = suggest_fn or fetch_google_suggestions
    llm_mode = _resolve_llm_mode(agent_id, agent_mode)
    llm_total = 0

    active_engines: Tuple[str, ...] = ("google", "tiktok") if eng == "both" else (eng,)
    per_engine_eval: Dict[str, Dict[str, Dict[str, Any]]] = {e: {} for e in active_engines}
    evaluated_by_key: Dict[str, Dict[str, Any]] = {}
    tested_keys: set[str] = set()
    errors: List[str] = []
    source_breakdown: Dict[str, int] = {"glasser_api": 0, "cache": 0, "empty": 0}
    rounds_detail: List[Dict[str, Any]] = []
    survivors: List[str] = []
    expand_ms = 0.0
    trends_ms = 0.0
    rounds_run = 0

    def _is_passing(rec: Dict[str, Any]) -> bool:
        return rec["trend_score"] >= min_score and rec["recent_mean"] >= min_recent and rec["status"] != "dead"

    def _select_survivors(pool_terms: List[str]) -> List[str]:
        recs = [evaluated_by_key[t.lower()] for t in pool_terms if t.lower() in evaluated_by_key]
        recs.sort(key=lambda r: (r["trend_score"], r["recent_mean"], r["mean"]), reverse=True)
        passed = [r["keyword"] for r in recs if _is_passing(r)]
        if passed:
            return passed
        nonzero = [r["keyword"] for r in recs if r["mean"] > 0.0]
        return nonzero[:3] if nonzero else [seed]

    def _eval_engine(
        e_name: str,
        round_idx: int,
        anchor: str,
        query_others: List[str],
        terms_to_score: List[str],
    ) -> Tuple[str, Dict[str, Dict[str, Any]], List[Optional[str]], List[str]]:
        if e_name == "tiktok":
            recs, srcs, errs = fetch_tiktok_7d_batch(
                terms_to_score,
                timeframe=tf,
                cache_dir=cache_dir,
                task_id=task_id,
                glasser_fn=glasser_fn,
                ctx=ctx,
            )
            for r in recs.values():
                r["round"] = round_idx
            return e_name, recs, srcs, errs

        pts_map, scale_map, srcs, errs = _fetch_trends_anchored_group(
            anchor,
            query_others,
            geo=resolved_geo,
            timeframe=tf,
            cache_dir=cache_dir,
            task_id=task_id,
            glasser_fn=glasser_fn,
            ctx=ctx,
        )
        round_scale = 1.0
        ak = anchor.lower()
        prior_map = per_engine_eval[e_name]
        if round_idx >= 2 and ak in prior_map and pts_map.get(ak):
            prior_mean = float(prior_map[ak]["mean"] or 0.0)
            cur_anchor = score_trend_series(anchor, pts_map[ak], scale=1.0)
            if prior_mean > 0.0 and cur_anchor["mean"] > 0.0:
                round_scale = prior_mean / cur_anchor["mean"]

        recs: Dict[str, Dict[str, Any]] = {}
        for term in terms_to_score:
            k = term.lower()
            rec = score_trend_series(term, pts_map.get(k, []), scale=round_scale * scale_map.get(k, 1.0))
            rec["round"] = round_idx
            recs[k] = rec
        return e_name, recs, srcs, errs

    for round_idx in range(1, max(1, int(max_rounds)) + 1):
        t_exp = time.monotonic()

        if round_idx == 1:
            carried: List[str] = []
            raw_new: List[str] = []
            if candidates:
                raw_new = [_sanitize_trend_term(c) for c in candidates]
            else:
                raw_new = _expand_round1_llm(
                    seed,
                    per_round - 1,
                    language=lang,
                    geo=resolved_geo,
                    agent_id=agent_id,
                    model=model,
                    agent_mode=llm_mode,
                    cwd=work_dir,
                    log=_log,
                    ctx=ctx,
                )
                llm_total += len(raw_new)

            new_terms: List[str] = []
            seen_r1 = {seed.lower()}
            for term in raw_new:
                clean = _sanitize_trend_term(term)
                if clean and clean.lower() not in seen_r1:
                    seen_r1.add(clean.lower())
                    new_terms.append(clean)
                    if len(new_terms) >= per_round - 1:
                        break
            if len(new_terms) < per_round - 1:
                new_terms.extend(
                    _top_up_candidates(
                        [seed] + new_terms,
                        (per_round - 1) - len(new_terms),
                        tested_keys=seen_r1,
                        language=lang,
                        geo=resolved_geo,
                        suggest_fn=suggest,
                    )
                )
            round_pool = [seed] + new_terms[: per_round - 1]
            anchor = seed
            query_others = new_terms[: per_round - 1]
        else:
            carried = survivors[: max(1, per_round // 2)]
            needed = max(1, per_round - len(carried))
            weak = [r["keyword"] for r in evaluated_by_key.values() if r["keyword"] not in carried]
            remixed_raw = _remix_survivors(
                seed,
                carried,
                weak,
                needed,
                language=lang,
                geo=resolved_geo,
                agent_id=agent_id,
                model=model,
                agent_mode=llm_mode,
                cwd=work_dir,
                log=_log,
                ctx=ctx,
            )
            llm_total += len(remixed_raw)
            new_terms = []
            seen_r2 = set(tested_keys)
            for term in remixed_raw:
                clean = _sanitize_trend_term(term)
                if clean and clean.lower() not in seen_r2:
                    seen_r2.add(clean.lower())
                    new_terms.append(clean)
                    if len(new_terms) >= needed:
                        break
            if len(new_terms) < needed:
                new_terms.extend(
                    _top_up_candidates(
                        carried,
                        needed - len(new_terms),
                        tested_keys=seen_r2,
                        language=lang,
                        geo=resolved_geo,
                        suggest_fn=suggest,
                    )
                )
            if not new_terms:
                expand_ms += (time.monotonic() - t_exp) * 1000.0
                break
            round_pool = carried + new_terms[:needed]
            anchor = carried[0]
            query_others = new_terms[:needed]

        expand_ms += (time.monotonic() - t_exp) * 1000.0
        rounds_run = round_idx
        terms_to_score = round_pool if round_idx == 1 else query_others

        t_tr = time.monotonic()
        if len(active_engines) == 1:
            eng_results = [_eval_engine(active_engines[0], round_idx, anchor, query_others, terms_to_score)]
        else:
            with ThreadPoolExecutor(max_workers=len(active_engines)) as epool:
                eng_results = list(
                    epool.map(
                        lambda e: _eval_engine(e, round_idx, anchor, query_others, terms_to_score),
                        active_engines,
                    )
                )
        trends_ms += (time.monotonic() - t_tr) * 1000.0

        for e_name, recs, srcs, errs in eng_results:
            per_engine_eval[e_name].update(recs)
            errors.extend(errs)
            for src in srcs:
                if src in source_breakdown:
                    source_breakdown[src] += 1
                else:
                    source_breakdown["empty"] += 1

        for term in terms_to_score:
            k = term.lower()
            tested_keys.add(k)
            per_eng = {e: per_engine_eval[e][k] for e in active_engines if k in per_engine_eval[e]}
            best_eng, best_rec = max(per_eng.items(), key=lambda item: item[1]["trend_score"])
            merged = dict(best_rec)
            merged["best_platform"] = best_eng
            merged["platforms"] = {
                e: _platform_snapshot(r, passing=_is_passing(r))
                for e, r in per_eng.items()
            }
            evaluated_by_key[k] = merged

        survivors = _select_survivors(round_pool)
        rounds_detail.append({
            "round": round_idx,
            "candidates_count": len(round_pool),
            "carried_survivors": carried,
            "new_candidates": round_pool if round_idx == 1 else query_others,
            "survivors": survivors,
        })

    evaluated = sorted(
        evaluated_by_key.values(),
        key=lambda r: (r["trend_score"], r["recent_mean"], r["mean"]),
        reverse=True,
    )
    passing = [r for r in evaluated if _is_passing(r)]
    trendy = passing[: max(1, int(top_k))]
    rejected = [
        {**r, "reason": "dead" if r["status"] == "dead" else ("low_recent" if r["recent_mean"] < min_recent else "below_min_score")}
        for r in evaluated
        if r not in passing
    ]

    trendy_by_platform = {
        plat: [
            r["keyword"]
            for r in sorted(
                evaluated,
                key=lambda item: ((item["platforms"].get(plat) or {}).get("trend_score", 0.0)),
                reverse=True,
            )
            if (r["platforms"].get(plat) or {}).get("passing")
        ][: max(1, int(top_k))]
        for plat in active_engines
    }

    fallback_used = False
    if trendy:
        trendy_keywords = [r["keyword"] for r in trendy]
    else:
        fallback_used = True
        trendy_keywords = [seed]

    queries = [
        {
            "kind": "original" if kw.lower() == seed.lower() else "trend_validated",
            "text": kw,
            "platforms": [
                p
                for p, pdata in ((evaluated_by_key.get(kw.lower()) or {}).get("platforms") or {}).items()
                if pdata.get("passing")
            ],
        }
        for kw in trendy_keywords
    ]

    now_dt = datetime.now(timezone.utc)
    slug = re.sub(r"[^a-z0-9]+", "-", seed.lower()).strip("-")[:40] or "seed"
    run_id = f"{now_dt.strftime('%Y%m%dT%H%M%SZ')}_{slug}"
    result = {
        "ok": not (errors and not evaluated),
        "run_id": run_id,
        "generated_at": now_dt.isoformat(),
        "seed_keyword": seed,
        "geo": resolved_geo,
        "timeframe": tf,
        "engine": eng,
        "rounds_run": rounds_run,
        "candidates_per_round": per_round,
        "llm_mode": llm_mode,
        "llm_generated_count": llm_total,
        "rounds_detail": rounds_detail,
        "trendy_keywords": trendy_keywords,
        "trendy_by_platform": trendy_by_platform,
        "queries": queries,
        "evaluated": evaluated,
        "rejected": rejected,
        "fallback_used": fallback_used,
        "source_breakdown": source_breakdown,
        "timings_ms": {
            "expand_ms": round(expand_ms, 1),
            "trends_ms": round(trends_ms, 1),
            "total_ms": round((time.monotonic() - t_start) * 1000.0, 1),
        },
        "errors": errors,
    }
    if save_run:
        try:
            runtime.atomic_write_json(work_dir / "runs" / f"{run_id}.json", result)
            runtime.atomic_write_json(work_dir / "latest.json", result)
        except OSError:
            pass
    return result


__all__ = [
    "TIKTOK_SEARCH_ENDPOINT",
    "TIKTOK_SEARCH_PROVIDER",
    "TIKTOK_SEARCH_VERSION",
    "TRENDS_ENDPOINT",
    "TRENDS_PROVIDER",
    "TRENDS_VERSION",
    "VALID_ENGINES",
    "VALID_TIMEFRAMES",
    "fetch_google_suggestions",
    "fetch_google_trends",
    "fetch_tiktok_7d_batch",
    "run_keyword_trend_7d",
    "score_tiktok_7d",
    "score_trend_series",
]

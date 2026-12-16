"""Browser CDP interaction helpers (follow pages/accounts) for inflow_research."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from loop.viral_analyzer import runtime
from loop.viral_analyzer.inflow_research.collect import (
    CDPClient,
    _ensure_browser,
    detect_auth_or_challenge,
)
from loop.viral_analyzer.inflow_research.config import (
    ChannelSpec,
    InflowConfig,
    load_channels_config,
)

_BUTTON_QUERY_JS = """(() => {
  const body = (document.body && document.body.innerText) || '';
  const btns = Array.from(document.querySelectorAll('[role="button"], button')).filter(el => {
    const r = el.getBoundingClientRect();
    const a = (el.getAttribute('aria-label') || '').trim();
    const t = (el.innerText || '').trim();
    return r.width > 0 && r.height > 0 && /^(Follow|Following|Theo dõi|Đang theo dõi)$/i.test(a || t);
  }).map(el => ({
    aria: (el.getAttribute('aria-label') || '').trim(),
    text: (el.innerText || '').trim(),
    rect: el.getBoundingClientRect().toJSON()
  }));
  return {url: location.href, body: body.slice(0, 400), btns};
})()"""

_FOLLOW_LABELS = {"follow", "theo dõi"}
_FOLLOWING_LABELS = {"following", "đang theo dõi"}

_LIKE_QUERY_JS = r"""(() => {
  const body = (document.body && document.body.innerText) || '';
  const btns = Array.from(document.querySelectorAll('[role="button"], button')).filter(el => {
    const r = el.getBoundingClientRect();
    const a = (el.getAttribute('aria-label') || '').trim();
    return r.width > 0 && r.height > 0 && r.top >= 0 && r.top < 900 && /^(Like|Unlike|Remove Like|Thích|Bỏ thích)\b/i.test(a);
  }).map(el => ({
    aria: (el.getAttribute('aria-label') || '').trim(),
    pressed: el.getAttribute('aria-pressed'),
    rect: el.getBoundingClientRect().toJSON()
  }));
  return {url: location.href, body: body.slice(0, 400), btns};
})()"""

_UNLIKE_RE = re.compile(r"^(?:Remove Like|Unlike|Bỏ thích)\b", re.I) if False else None


def _is_label(btn: Dict[str, Any], labels: set[str]) -> bool:
    return (
        str(btn.get("aria") or "").strip().lower() in labels
        or str(btn.get("text") or "").strip().lower() in labels
    )


def follow_page_on_channel(
    channel: ChannelSpec,
    target_url: str,
    config: InflowConfig,
    *,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Open `target_url` in `channel`'s Chrome CDP session and follow if not already following."""
    url = (target_url or "").strip()
    if not url:
        return {"channel_id": channel.channel_id, "target_url": url, "status": "invalid_url"}

    with runtime.SINGLE_FLIGHT.acquire(f"inflow_profile:{channel.profile_key}"):
        spawned_proc = None
        client = None
        try:
            if cdp_factory is not None:
                ws_url = channel.cdp_url or f"ws://127.0.0.1:{channel.cdp_port or 9222}/devtools/page/mock"
                client = cdp_factory(ws_url)
            else:
                ws_url, spawned_proc = _ensure_browser(channel, config)
                client = CDPClient(ws_url, timeout=15.0)

            client.call("Page.enable")
            client.call("Runtime.enable")
            client.call("Page.navigate", {"url": url}, timeout=25.0)
            sleep_fn(3.5)

            before = (
                client.call("Runtime.evaluate", {"expression": _BUTTON_QUERY_JS, "returnByValue": True}).get("result")
                or {}
            ).get("value") or {}
            cur_url = str(before.get("url") or url)
            chal = detect_auth_or_challenge(cur_url, str(before.get("body") or ""))
            if chal:
                return {"channel_id": channel.channel_id, "target_url": url, "status": chal}

            btns = before.get("btns") or []
            # Prefer header Follow/Following button (top 450px) over suggested-card Follow buttons below.
            header_btns = [b for b in btns if float((b.get("rect") or {}).get("top", 0)) < 450] or btns
            if any(_is_label(b, _FOLLOWING_LABELS) for b in header_btns):
                return {"channel_id": channel.channel_id, "target_url": url, "status": "already_following"}

            follow_btns = [b for b in header_btns if _is_label(b, _FOLLOW_LABELS)]
            if not follow_btns:
                return {"channel_id": channel.channel_id, "target_url": url, "status": "button_not_found"}

            rect = follow_btns[0]["rect"]
            cx = float(rect["left"]) + float(rect["width"]) / 2.0
            cy = float(rect["top"]) + float(rect["height"]) / 2.0
            for ev_type in ("mousePressed", "mouseReleased"):
                client.call(
                    "Input.dispatchMouseEvent",
                    {"type": ev_type, "x": cx, "y": cy, "button": "left", "clickCount": 1},
                )
            sleep_fn(2.5)

            after = (
                client.call("Runtime.evaluate", {"expression": _BUTTON_QUERY_JS, "returnByValue": True}).get("result")
                or {}
            ).get("value") or {}
            after_btns = after.get("btns") or []
            after_header = [b for b in after_btns if float((b.get("rect") or {}).get("top", 0)) < 450] or after_btns
            status = "followed" if any(_is_label(b, _FOLLOWING_LABELS) for b in after_header) else "clicked"
            return {"channel_id": channel.channel_id, "target_url": url, "status": status}
        except Exception as exc:
            return {"channel_id": channel.channel_id, "target_url": url, "status": "error", "error": str(exc)}
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            if spawned_proc is not None:
                try:
                    spawned_proc.terminate()
                except Exception:
                    pass


def follow_pages(
    channels: Sequence[ChannelSpec],
    target_urls: Optional[Sequence[str]],
    config: InflowConfig,
    *,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> List[Dict[str, Any]]:
    """Follow `target_urls` (or each channel's own `follow_pages` when omitted) across channels."""
    explicit_urls = [str(u).strip() for u in (target_urls or ()) if str(u).strip()]
    if not channels:
        return []

    def _run_channel(ch: ChannelSpec) -> List[Dict[str, Any]]:
        urls = explicit_urls or list(ch.follow_pages)
        out: List[Dict[str, Any]] = []
        for idx, target_url in enumerate(urls):
            if idx > 0:
                sleep_fn(1.5)
            res = follow_page_on_channel(ch, target_url, config, cdp_factory=cdp_factory, sleep_fn=sleep_fn)
            out.append(res)
            if res.get("status") in {"auth_required", "challenge_detected"}:
                break
        return out

    workers = max(1, min(config.max_workers, len(channels)))
    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for ch_results in ex.map(_run_channel, channels):
            results.extend(ch_results)
    return results


_UNLIKE_PREFIXES = ("remove like", "unlike", "bỏ thích")
_LIKE_PREFIXES = ("like", "thích")


def _is_already_liked(btn: Dict[str, Any]) -> bool:
    aria = str(btn.get("aria") or "").strip().lower()
    return str(btn.get("pressed") or "").lower() == "true" or aria.startswith(_UNLIKE_PREFIXES)


def _is_unliked_like_btn(btn: Dict[str, Any]) -> bool:
    aria = str(btn.get("aria") or "").strip().lower()
    return not _is_already_liked(btn) and aria.startswith(_LIKE_PREFIXES)


def like_reel_on_channel(
    channel: ChannelSpec,
    reel_url: str,
    config: InflowConfig,
    *,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Open `reel_url` in `channel`'s Chrome CDP session and drop a Like if not already liked."""
    url = (reel_url or "").strip()
    if not url:
        return {"channel_id": channel.channel_id, "reel_url": url, "status": "invalid_url"}

    with runtime.SINGLE_FLIGHT.acquire(f"inflow_profile:{channel.profile_key}"):
        spawned_proc = None
        client = None
        try:
            if cdp_factory is not None:
                ws_url = channel.cdp_url or f"ws://127.0.0.1:{channel.cdp_port or 9222}/devtools/page/mock"
                client = cdp_factory(ws_url)
            else:
                ws_url, spawned_proc = _ensure_browser(channel, config)
                client = CDPClient(ws_url, timeout=15.0)

            client.call("Page.enable")
            client.call("Runtime.enable")
            client.call("Page.navigate", {"url": url}, timeout=25.0)
            sleep_fn(2.5)

            before: Dict[str, Any] = {}
            btns: List[Dict[str, Any]] = []
            for attempt in range(4):
                before = (
                    client.call("Runtime.evaluate", {"expression": _LIKE_QUERY_JS, "returnByValue": True}).get("result")
                    or {}
                ).get("value") or {}
                cur_url = str(before.get("url") or url)
                chal = detect_auth_or_challenge(cur_url, str(before.get("body") or ""))
                if chal:
                    return {"channel_id": channel.channel_id, "reel_url": url, "status": chal}
                btns = before.get("btns") or []
                if btns or attempt == 3:
                    break
                sleep_fn(1.0)
            if any(_is_already_liked(b) for b in btns):
                return {"channel_id": channel.channel_id, "reel_url": url, "status": "already_liked"}

            like_btns = [b for b in btns if _is_unliked_like_btn(b)]
            if not like_btns:
                return {"channel_id": channel.channel_id, "reel_url": url, "status": "button_not_found"}

            rect = like_btns[0]["rect"]
            cx = float(rect["left"]) + float(rect["width"]) / 2.0
            cy = float(rect["top"]) + float(rect["height"]) / 2.0
            for ev_type in ("mousePressed", "mouseReleased"):
                client.call(
                    "Input.dispatchMouseEvent",
                    {"type": ev_type, "x": cx, "y": cy, "button": "left", "clickCount": 1},
                )
            sleep_fn(1.5)

            after = (
                client.call("Runtime.evaluate", {"expression": _LIKE_QUERY_JS, "returnByValue": True}).get("result")
                or {}
            ).get("value") or {}
            after_btns = after.get("btns") or []
            status = "liked" if any(_is_already_liked(b) for b in after_btns) else "clicked"
            return {"channel_id": channel.channel_id, "reel_url": url, "status": status}
        except Exception as exc:
            return {"channel_id": channel.channel_id, "reel_url": url, "status": "error", "error": str(exc)}
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass
            if spawned_proc is not None:
                try:
                    spawned_proc.terminate()
                except Exception:
                    pass


def like_reels(
    channels: Sequence[ChannelSpec],
    reel_urls_by_channel: Dict[str, Sequence[str]],
    config: InflowConfig,
    *,
    cdp_factory: Optional[Callable[[str], Any]] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> List[Dict[str, Any]]:
    """Like each channel's target reel URLs in parallel across distinct profiles."""
    if not channels:
        return []

    def _run_channel(ch: ChannelSpec) -> List[Dict[str, Any]]:
        urls = [str(u).strip() for u in (reel_urls_by_channel.get(ch.channel_id) or ()) if str(u).strip()]
        out: List[Dict[str, Any]] = []
        for idx, reel_url in enumerate(urls):
            if idx > 0:
                sleep_fn(1.5)
            res = like_reel_on_channel(ch, reel_url, config, cdp_factory=cdp_factory, sleep_fn=sleep_fn)
            out.append(res)
            if res.get("status") in {"auth_required", "challenge_detected"}:
                break
        return out

    workers = max(1, min(config.max_workers, len(channels)))
    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for ch_results in ex.map(_run_channel, channels):
            results.extend(ch_results)
    return results


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m loop.viral_analyzer.inflow_research.interactions",
        description="Follow target pages or like reels across controlled inflow channels.",
    )
    parser.add_argument("--channels", type=Path, required=True, help="Path to channels JSON config")
    parser.add_argument("--topic", action="append", default=[], help="Filter channels by topic")
    parser.add_argument(
        "--follow",
        nargs="*",
        default=None,
        help="Optional page/profile URLs to follow on all channels (defaults to each channel's `follow_pages`)",
    )
    parser.add_argument(
        "--like",
        nargs="+",
        default=None,
        help="One or more reel URLs to like across all selected channels",
    )
    parser.add_argument("--workers", type=int, default=3, help="Parallel browser workers (default: 3)")
    parser.add_argument("--headless", action="store_true", help="Force headless Chrome")
    args = parser.parse_args(argv)

    channels = load_channels_config(args.channels)
    selected_topics = {t.strip() for raw in (args.topic or []) for t in str(raw).split(",") if t.strip()}
    if selected_topics:
        channels = [c for c in channels if c.topic in selected_topics]
        if not channels:
            parser.error(f"No channels matched --topic {sorted(selected_topics)}.")

    cfg = InflowConfig(
        channels=channels,
        max_workers=max(1, args.workers),
        headless=True if args.headless else None,
    )
    if args.like:
        results = like_reels(channels, {c.channel_id: args.like for c in channels}, cfg)
    else:
        results = follow_pages(channels, args.follow, cfg)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

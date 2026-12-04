"""User actor profile storage and management for consistent video and voice generation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from typing import Any, Dict, List, Optional

from tools.common.clock import now_iso
from backend.db import ro, tx


DEFAULT_PROFILE: Dict[str, Any] = {
    "gender": "male",
    "age": 28,
    "name": "",
    "voice_tone": "Bắc",
    "language": "vi",
}


def normalize_language(value: Any) -> str:
    raw = str(value or "vi").strip().lower()
    if raw in ("en", "eng", "english") or raw.startswith("en-"):
        return "en"
    return "vi"

BRAND_FIELDS = ("identity", "audience", "differentiator", "tone")
MAX_BRAND_KEYWORDS = 20
MAX_BRAND_KEYWORD_LEN = 80
MAX_LIKED_BRANDS = 100


def normalize_liked_brands(value: Any, limit: int = MAX_LIKED_BRANDS) -> List[Dict[str, Any]]:
    if not isinstance(value, list):
        return []
    seen: set[str] = set()
    result: List[Dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()[:500]
        handle = str(item.get("handle") or "").strip()[:120]
        name = str(item.get("name") or handle).strip()[:120]
        platform = str(item.get("platform") or "web").strip()[:40]
        if not name and not url:
            continue
        dedup_key = (url or f"{platform}:{handle or name}").lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        thumbs = [
            str(t).strip()[:120_000]
            for t in (item.get("thumbnails") or [])
            if isinstance(t, str) and str(t).strip().startswith(("http://", "https://", "data:image/"))
        ][:3]
        entry: Dict[str, Any] = {
            "name": name or url,
            "handle": handle,
            "url": url,
            "platform": platform,
        }
        try:
            followers = int(item.get("followers") or 0)
        except (TypeError, ValueError):
            followers = 0
        if followers > 0:
            entry["followers"] = followers
        rel_score = item.get("relevance_score")
        if rel_score is not None:
            try:
                entry["relevance_score"] = max(0, min(100, int(rel_score)))
            except (TypeError, ValueError):
                pass
        if thumbs:
            entry["thumbnails"] = thumbs
        result.append(entry)
        if len(result) >= limit:
            break
    return result


def normalize_brand_keywords(value: Any, limit: int = MAX_BRAND_KEYWORDS) -> List[str]:
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",")]
    elif isinstance(value, list):
        items = [str(part or "").strip() for part in value]
    else:
        return []
    seen: set[str] = set()
    result: List[str] = []
    for item in items:
        cleaned = item[:MAX_BRAND_KEYWORD_LEN].strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
        if len(result) >= limit:
            break
    return result


def normalize_brand_profile(data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    raw = data if isinstance(data, dict) else {}
    normalized: Dict[str, Any] = {field: str(raw.get(field) or "").strip()[:500] for field in BRAND_FIELDS}
    normalized["keywords"] = normalize_brand_keywords(raw.get("keywords"))
    normalized["liked_brands"] = normalize_liked_brands(raw.get("liked_brands"))
    return normalized


def _parse_brand_json(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return normalize_brand_profile(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return normalize_brand_profile(json.loads(raw))
        except (ValueError, TypeError):
            pass
    return normalize_brand_profile(None)


ASSISTANT_CHAT_MODES = ("brand_setup",)
MAX_ASSISTANT_MESSAGES = 40


def normalize_assistant_chat(data: Any) -> Dict[str, List[Dict[str, Any]]]:
    raw = data if isinstance(data, dict) else {}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for mode in ASSISTANT_CHAT_MODES:
        items = raw.get(mode)
        cleaned: List[Dict[str, Any]] = []
        if isinstance(items, list):
            for msg in items[-MAX_ASSISTANT_MESSAGES:]:
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "").strip().lower()
                if role not in ("user", "assistant"):
                    continue
                content = str(msg.get("content") or "").strip()[:4000]
                if not content:
                    continue
                entry: Dict[str, Any] = {
                    "id": str(msg.get("id") or "")[:64] or f"{role[0]}-{len(cleaned)}",
                    "role": role,
                    "content": content,
                }
                if isinstance(msg.get("brandDraft"), dict):
                    draft = {
                        f: str(msg["brandDraft"].get(f) or "").strip()[:500]
                        for f in BRAND_FIELDS
                        if str(msg["brandDraft"].get(f) or "").strip()
                    }
                    if draft:
                        entry["brandDraft"] = draft
                kws = normalize_brand_keywords(msg.get("keywords"), limit=10)
                if kws:
                    entry["keywords"] = kws
                if msg.get("saved"):
                    entry["saved"] = True
                cleaned.append(entry)
        out[mode] = cleaned
    return out


def _parse_assistant_chat_json(raw: Any) -> Dict[str, List[Dict[str, Any]]]:
    if isinstance(raw, dict):
        return normalize_assistant_chat(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            return normalize_assistant_chat(json.loads(raw))
        except (ValueError, TypeError):
            pass
    return normalize_assistant_chat(None)


def normalize_actor_profile(data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    raw = dict(data or {})
    raw_gender = str(raw.get("gender") or "male").strip().lower()
    gender = "female" if raw_gender in ("female", "nữ", "nu", "woman") else "male"
    try:
        age = int(raw.get("age", 28))
    except (ValueError, TypeError):
        age = 28
    if age < 10 or age > 100:
        age = 28
    raw_tone = str(raw.get("voice_tone") or "Bắc").strip()
    tone_lower = raw_tone.lower()
    if tone_lower in ("bắc", "bac", "north", "northern"):
        tone = "Bắc"
    elif tone_lower in ("nam", "south", "southern"):
        tone = "Nam"
    elif tone_lower in ("trung", "central"):
        tone = "Trung"
    else:
        tone = "Bắc" if tone_lower in ("natural", "") else raw_tone[:50]
    name = str(raw.get("name") or "").strip()[:100]
    return {
        "gender": gender,
        "age": age,
        "name": name,
        "voice_tone": tone,
    }


class UserProfileStore:
    def __init__(self) -> None:
        self._memory_cache: Dict[str, Dict[str, Any]] = {}

    def get_profile(self, user_id: str) -> Dict[str, Any]:
        try:
            with ro() as conn:
                cur = conn.execute(
                    "SELECT gender, age, name, voice_tone, brand_json, assistant_chat_json, language, updated_at FROM user_profiles WHERE user_id = %s",
                    (user_id,),
                )
                row = cur.fetchone()
                if row:
                    return {
                        "user_id": user_id,
                        "gender": row[0],
                        "age": row[1],
                        "name": row[2] or "",
                        "voice_tone": row[3] or "Bắc",
                        "brand": _parse_brand_json(row[4]),
                        "assistant_chat": _parse_assistant_chat_json(row[5]),
                        "language": normalize_language(row[6]),
                        "updated_at": row[7],
                    }
        except Exception:
            pass

        cached = self._memory_cache.get(user_id)
        if cached:
            return dict(cached)

        return {
            "user_id": user_id,
            "gender": "male",
            "age": 28,
            "name": "",
            "voice_tone": "Bắc",
            "brand": normalize_brand_profile(None),
            "assistant_chat": normalize_assistant_chat(None),
            "language": "vi",
            "updated_at": now_iso(),
        }

    def save_profile(self, user_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        existing = self.get_profile(user_id)
        merged_actor = {
            "gender": data.get("gender", existing.get("gender")),
            "age": data.get("age", existing.get("age")),
            "name": data.get("name", existing.get("name")),
            "voice_tone": data.get("voice_tone", existing.get("voice_tone")),
        }
        norm = normalize_actor_profile(merged_actor)
        brand = (
            normalize_brand_profile({**(existing.get("brand") or {}), **data["brand"]})
            if isinstance(data.get("brand"), dict)
            else normalize_brand_profile(existing.get("brand"))
        )
        assistant_chat = (
            normalize_assistant_chat(data["assistant_chat"])
            if isinstance(data.get("assistant_chat"), dict)
            else normalize_assistant_chat(existing.get("assistant_chat"))
        )
        language = normalize_language(data.get("language", existing.get("language", "vi")))
        updated = now_iso()
        record = {
            "user_id": user_id,
            "gender": norm["gender"],
            "age": norm["age"],
            "name": norm["name"],
            "voice_tone": norm["voice_tone"],
            "brand": brand,
            "assistant_chat": assistant_chat,
            "language": language,
            "updated_at": updated,
        }
        self._memory_cache[user_id] = record

        try:
            with tx() as conn:
                conn.execute(
                    """
                    INSERT INTO user_profiles (user_id, gender, age, name, voice_tone, brand_json, assistant_chat_json, language, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (user_id) DO UPDATE SET
                        gender = EXCLUDED.gender,
                        age = EXCLUDED.age,
                        name = EXCLUDED.name,
                        voice_tone = EXCLUDED.voice_tone,
                        brand_json = EXCLUDED.brand_json,
                        assistant_chat_json = EXCLUDED.assistant_chat_json,
                        language = EXCLUDED.language,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (
                        record["user_id"],
                        record["gender"],
                        record["age"],
                        record["name"],
                        record["voice_tone"],
                        json.dumps(brand, ensure_ascii=False),
                        json.dumps(assistant_chat, ensure_ascii=False),
                        record["language"],
                        record["updated_at"],
                    ),
                )
        except Exception:
            pass

        return record

    def claim_temp_profile(self, temp_user_id: str, user_id: str) -> Dict[str, Any]:
        """Merge a temporary user's brand/liked_brands into `user_id` and delete the temp row."""
        if not temp_user_id or temp_user_id == user_id:
            return self.get_profile(user_id)
        temp_prof = self.get_profile(temp_user_id)
        temp_brand = temp_prof.get("brand") or {}
        real_prof = self.get_profile(user_id)
        real_brand = real_prof.get("brand") or {}

        merged_brand: Dict[str, Any] = {
            field: real_brand.get(field) or temp_brand.get(field) or ""
            for field in BRAND_FIELDS
        }
        merged_brand["keywords"] = normalize_brand_keywords(
            [*(real_brand.get("keywords") or []), *(temp_brand.get("keywords") or [])]
        )
        merged_brand["liked_brands"] = normalize_liked_brands(
            [*(temp_brand.get("liked_brands") or []), *(real_brand.get("liked_brands") or [])]
        )
        saved = self.save_profile(user_id, {"brand": merged_brand})
        self._memory_cache.pop(temp_user_id, None)
        try:
            with tx() as conn:
                conn.execute("DELETE FROM user_profiles WHERE user_id = %s", (temp_user_id,))
        except Exception:
            pass
        return saved

    def cleanup_expired_temp_profiles(self, max_age_seconds: int = 30 * 24 * 3600) -> int:
        """Delete unconverted temporary `user-<digits>` profiles older than `max_age_seconds`."""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat(timespec="seconds")
        expired_keys = [
            uid for uid, prof in list(self._memory_cache.items())
            if uid.startswith("user-") and str(prof.get("updated_at") or "") < cutoff
        ]
        for uid in expired_keys:
            self._memory_cache.pop(uid, None)
        deleted = len(expired_keys)
        try:
            with tx() as conn:
                cur = conn.execute(
                    "DELETE FROM user_profiles WHERE user_id ~ '^user-[0-9]{10,16}$' AND updated_at < %s RETURNING user_id",
                    (cutoff,),
                )
                deleted = max(deleted, len(cur.fetchall()))
        except Exception:
            pass
        return deleted


USER_PROFILE_STORE = UserProfileStore()

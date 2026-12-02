"""Standard MCP OAuth 2.1 (Authorization Code + PKCE S256 + RFC 7591/8414/9728)."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse
import urllib.request

ACCESS_TOKEN_TTL_SEC = 3600
REFRESH_TOKEN_TTL_SEC = 30 * 24 * 3600
AUTH_CODE_TTL_SEC = 300
_ALLOWED_AUTH_METHODS = {"none", "client_secret_post", "client_secret_basic"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _valid_redirect_uri(uri: str) -> bool:
    raw = str(uri or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if not scheme or scheme in {"javascript", "data", "vbscript"}:
        return False
    if scheme == "http":
        return parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if scheme == "https":
        return bool(parsed.netloc)
    return True


def protected_resource_metadata(origin: str) -> Dict[str, Any]:
    base = origin.rstrip("/")
    return {
        "resource": f"{base}/mcp",
        "resource_name": "AIBrand",
        "authorization_servers": [base],
        "bearer_methods_supported": ["header"],
        "scopes_supported": ["mcp:tools"],
    }


def authorization_server_metadata(origin: str) -> Dict[str, Any]:
    base = origin.rstrip("/")
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token", "client_credentials"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": sorted(_ALLOWED_AUTH_METHODS),
        "scopes_supported": ["mcp:tools"],
        "client_id_metadata_document_supported": True,
    }


def _oauth_err(error: str, description: str) -> Tuple[int, Dict[str, str]]:
    return 400, {"error": error, "error_description": description}


class OAuthStore:
    """Postgres-backed OAuth 2.1 store with in-memory fallback for DB-less tests."""

    def __init__(self) -> None:
        self._clients: Dict[str, Dict[str, Any]] = {}
        self._codes: Dict[str, Dict[str, Any]] = {}
        self._tokens: Dict[str, Dict[str, Any]] = {}

    def register_client(self, body: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("Request body must be a JSON object.")
        raw_uris = body.get("redirect_uris")
        if not isinstance(raw_uris, list) or not raw_uris:
            raise ValueError("redirect_uris must be a non-empty list.")
        redirect_uris = [str(u).strip() for u in raw_uris]
        if any(not _valid_redirect_uri(u) for u in redirect_uris):
            raise ValueError("Invalid redirect_uri.")

        client_name = str(body.get("client_name") or "MCP Client").strip()[:120] or "MCP Client"
        auth_method = str(body.get("token_endpoint_auth_method") or "none").strip()
        if auth_method not in _ALLOWED_AUTH_METHODS:
            raise ValueError(f"Unsupported token_endpoint_auth_method: {auth_method}")

        client_id = f"aib_cid_{secrets.token_urlsafe(16)}"
        client_secret = f"aib_csec_{secrets.token_urlsafe(32)}" if auth_method != "none" else None
        secret_hash = _sha256_hex(client_secret) if client_secret else None
        created_at = _now_iso()

        record = {
            "client_id": client_id,
            "client_secret_hash": secret_hash,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": auth_method,
            "created_at": created_at,
        }
        self._clients[client_id] = record
        try:
            from backend.db import tx

            with tx() as conn:
                conn.execute(
                    """
                    INSERT INTO oauth_clients (client_id, client_secret_hash, client_name, redirect_uris_json, token_endpoint_auth_method, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (client_id, secret_hash, client_name, json.dumps(redirect_uris), auth_method, created_at),
                )
        except Exception:
            pass

        resp: Dict[str, Any] = {
            "client_id": client_id,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": auth_method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }
        if client_secret:
            resp["client_secret"] = client_secret
            resp["client_secret_expires_at"] = 0
        return resp

    def get_client(self, client_id: str) -> Optional[Dict[str, Any]]:
        cid = str(client_id or "").strip()
        if not cid:
            return None
        try:
            from backend.db import ro

            with ro() as conn:
                row = conn.execute(
                    "SELECT client_id, client_secret_hash, client_name, redirect_uris_json, token_endpoint_auth_method, owner_user_id, created_at "
                    "FROM oauth_clients WHERE client_id = %s",
                    (cid,),
                ).fetchone()
                if row:
                    return {
                        "client_id": row[0],
                        "client_secret_hash": row[1],
                        "client_name": row[2],
                        "redirect_uris": json.loads(row[3]),
                        "token_endpoint_auth_method": row[4],
                        "owner_user_id": row[5],
                        "created_at": row[6],
                    }
        except Exception:
            pass
        cached = self._clients.get(cid)
        if cached:
            return cached
        if cid.startswith("https://"):
            return self._fetch_cimd_client(cid)
        return None

    def _fetch_cimd_client(self, client_url: str) -> Optional[Dict[str, Any]]:
        parsed = urlparse(client_url)
        host = (parsed.hostname or "").strip().lower()
        if parsed.scheme != "https" or not host or not parsed.path or parsed.path == "/":
            return None
        if host in {"localhost", "127.0.0.1", "::1"}:
            return None
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                return None
        except ValueError:
            pass

        req = urllib.request.Request(
            client_url,
            headers={"Accept": "application/json", "User-Agent": "AIBrand-MCP-OAuth/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read(65536)
            doc = json.loads(raw.decode("utf-8"))
        except Exception:
            return None

        if not isinstance(doc, dict) or doc.get("client_id") != client_url:
            return None
        raw_uris = doc.get("redirect_uris")
        if not isinstance(raw_uris, list) or not raw_uris:
            return None
        redirect_uris = [str(u).strip() for u in raw_uris]
        if any(not _valid_redirect_uri(u) for u in redirect_uris):
            return None

        client_name = str(doc.get("client_name") or host or "MCP Client").strip()[:120] or "MCP Client"
        auth_method = str(doc.get("token_endpoint_auth_method") or "none").strip()
        if auth_method not in _ALLOWED_AUTH_METHODS:
            auth_method = "none"

        record = {
            "client_id": client_url,
            "client_secret_hash": None,
            "client_name": client_name,
            "redirect_uris": redirect_uris,
            "token_endpoint_auth_method": auth_method,
            "owner_user_id": None,
            "created_at": _now_iso(),
        }
        self._clients[client_url] = record
        return record

    def get_user_client(self, user_id: str) -> Optional[Dict[str, Any]]:
        uid = str(user_id or "").strip()
        if not uid:
            return None
        try:
            from backend.db import ro

            with ro() as conn:
                row = conn.execute(
                    "SELECT client_id, client_name, created_at FROM oauth_clients WHERE owner_user_id = %s ORDER BY created_at DESC LIMIT 1",
                    (uid,),
                ).fetchone()
                if row:
                    return {"client_id": row[0], "client_name": row[1], "created_at": row[2]}
                return None
        except Exception:
            for rec in self._clients.values():
                if rec.get("owner_user_id") == uid:
                    return {
                        "client_id": rec["client_id"],
                        "client_name": rec["client_name"],
                        "created_at": rec["created_at"],
                    }
            return None

    def issue_user_client(self, user_id: str, client_name: str = "AIBrand") -> Dict[str, Any]:
        uid = str(user_id or "").strip()
        if not uid:
            raise ValueError("user_id is required.")
        client_id = f"aib_cid_{secrets.token_urlsafe(16)}"
        client_secret = f"aib_csec_{secrets.token_urlsafe(32)}"
        secret_hash = _sha256_hex(client_secret)
        created_at = _now_iso()
        record = {
            "client_id": client_id,
            "client_secret_hash": secret_hash,
            "client_name": client_name,
            "redirect_uris": ["*"],
            "token_endpoint_auth_method": "client_secret_post",
            "owner_user_id": uid,
            "created_at": created_at,
        }
        for old_id in [cid for cid, rec in self._clients.items() if rec.get("owner_user_id") == uid]:
            self._clients.pop(old_id, None)
        self._clients[client_id] = record
        try:
            from backend.db import tx

            with tx() as conn:
                conn.execute("DELETE FROM oauth_clients WHERE owner_user_id = %s", (uid,))
                conn.execute(
                    """
                    INSERT INTO oauth_clients (client_id, client_secret_hash, client_name, redirect_uris_json, token_endpoint_auth_method, owner_user_id, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (client_id, secret_hash, client_name, json.dumps(["*"]), "client_secret_post", uid, created_at),
                )
        except Exception:
            pass
        return {
            "client_id": client_id,
            "client_secret": client_secret,
            "client_name": client_name,
            "created_at": created_at,
        }

    def validate_authorize_request(
        self,
        client_id: str,
        redirect_uri: str,
        response_type: str,
        code_challenge: str,
        code_challenge_method: str,
    ) -> Dict[str, Any]:
        if response_type != "code":
            raise ValueError("response_type must be 'code'.")
        if code_challenge_method != "S256" or not str(code_challenge or "").strip():
            raise ValueError("PKCE code_challenge with code_challenge_method=S256 is required.")
        client = self.get_client(client_id)
        if not client:
            raise ValueError("Unknown client_id.")
        if "*" in client["redirect_uris"]:
            if not _valid_redirect_uri(redirect_uri):
                raise ValueError("Invalid redirect_uri.")
        elif redirect_uri not in client["redirect_uris"]:
            raise ValueError("redirect_uri does not match registered client.")
        return client

    def check_one_to_one_binding(self, client_id: str, user_id: str) -> None:
        """Enforce 1:1 binding between a ChatGPT/CIMD client_id and an AIBrand user_id."""
        client = self.get_client(client_id)
        if client and client.get("owner_user_id") and client["owner_user_id"] != user_id:
            raise ValueError("This OAuth client belongs to another AIBrand account.")
        if not client_id.startswith("https://"):
            return

        now = time.time()
        other_uid: Optional[str] = None
        other_chatgpt_cid: Optional[str] = None
        try:
            from backend.db import ro

            with ro() as conn:
                row = conn.execute(
                    "SELECT user_id FROM oauth_tokens "
                    "WHERE client_id = %s AND user_id <> %s AND revoked = FALSE AND refresh_expires_at > %s LIMIT 1",
                    (client_id, user_id, now),
                ).fetchone()
                if row:
                    other_uid = row[0]
                if not other_uid and client_id.startswith("https://chatgpt.com/"):
                    row2 = conn.execute(
                        "SELECT client_id FROM oauth_tokens "
                        "WHERE user_id = %s AND client_id LIKE 'https://chatgpt.com/%%' AND client_id <> %s "
                        "AND revoked = FALSE AND refresh_expires_at > %s LIMIT 1",
                        (user_id, client_id, now),
                    ).fetchone()
                    if row2:
                        other_chatgpt_cid = row2[0]
        except Exception:
            for rec in self._tokens.values():
                if rec["revoked"] or rec["refresh_expires_at"] <= now:
                    continue
                if rec["client_id"] == client_id and rec["user_id"] != user_id:
                    other_uid = rec["user_id"]
                    break
                if (
                    client_id.startswith("https://chatgpt.com/")
                    and rec["user_id"] == user_id
                    and rec["client_id"].startswith("https://chatgpt.com/")
                    and rec["client_id"] != client_id
                ):
                    other_chatgpt_cid = rec["client_id"]
                    break

        if other_uid:
            raise ValueError("This ChatGPT/MCP connection is already linked to another AIBrand account.")
        if other_chatgpt_cid:
            raise ValueError("Your AIBrand account is already linked to another ChatGPT account.")

    def create_authorization_code(
        self,
        client_id: str,
        user_id: str,
        redirect_uri: str,
        code_challenge: str,
        scope: str = "mcp:tools",
    ) -> str:
        self.check_one_to_one_binding(client_id, user_id)
        raw_code = f"aib_code_{secrets.token_urlsafe(24)}"
        code_hash = _sha256_hex(raw_code)
        expires_at = time.time() + AUTH_CODE_TTL_SEC
        clean_scope = str(scope or "").strip() or "mcp:tools"
        self._codes[code_hash] = {
            "client_id": client_id,
            "user_id": user_id,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "scope": clean_scope,
            "expires_at": expires_at,
            "used": False,
        }
        try:
            from backend.db import tx

            with tx() as conn:
                conn.execute(
                    """
                    INSERT INTO oauth_codes (code_hash, client_id, user_id, redirect_uri, code_challenge, scope, expires_at, used)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE)
                    """,
                    (code_hash, client_id, user_id, redirect_uri, code_challenge, clean_scope, expires_at),
                )
        except Exception:
            pass
        return raw_code

    def _mint_tokens(self, client_id: str, user_id: str, scope: str) -> Dict[str, Any]:
        access_token = f"aib_oat_{secrets.token_urlsafe(32)}"
        refresh_token = f"aib_ort_{secrets.token_urlsafe(32)}"
        access_hash = _sha256_hex(access_token)
        refresh_hash = _sha256_hex(refresh_token)
        now = time.time()
        access_exp = now + ACCESS_TOKEN_TTL_SEC
        refresh_exp = now + REFRESH_TOKEN_TTL_SEC
        created_at = _now_iso()

        for rec in self._tokens.values():
            if rec["client_id"] == client_id and rec["user_id"] == user_id and not rec["revoked"]:
                rec["revoked"] = True
        self._tokens[access_hash] = {
            "access_token_hash": access_hash,
            "refresh_token_hash": refresh_hash,
            "client_id": client_id,
            "user_id": user_id,
            "scope": scope,
            "access_expires_at": access_exp,
            "refresh_expires_at": refresh_exp,
            "revoked": False,
            "created_at": created_at,
        }
        try:
            from backend.db import tx

            with tx() as conn:
                conn.execute(
                    "UPDATE oauth_tokens SET revoked = TRUE WHERE client_id = %s AND user_id = %s AND revoked = FALSE",
                    (client_id, user_id),
                )
                conn.execute(
                    """
                    INSERT INTO oauth_tokens (access_token_hash, refresh_token_hash, client_id, user_id, scope, access_expires_at, refresh_expires_at, revoked, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, FALSE, %s)
                    """,
                    (access_hash, refresh_hash, client_id, user_id, scope, access_exp, refresh_exp, created_at),
                )
        except Exception:
            pass

        return {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": ACCESS_TOKEN_TTL_SEC,
            "refresh_token": refresh_token,
            "scope": scope,
        }

    def exchange_token(
        self,
        params: Dict[str, Any],
        basic_auth: Optional[Tuple[str, str]] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        grant_type = str(params.get("grant_type") or "").strip()
        client_id = str((basic_auth[0] if basic_auth else None) or params.get("client_id") or "").strip()
        client_secret = str((basic_auth[1] if basic_auth else None) or params.get("client_secret") or "").strip()

        client = self.get_client(client_id)
        if not client:
            return _oauth_err("invalid_client", "Unknown client_id.")
        if client["client_secret_hash"]:
            if not client_secret or not hmac.compare_digest(_sha256_hex(client_secret), client["client_secret_hash"]):
                return _oauth_err("invalid_client", "Invalid client_secret.")

        if grant_type == "authorization_code":
            raw_code = str(params.get("code") or "").strip()
            redirect_uri = str(params.get("redirect_uri") or "").strip()
            verifier = str(params.get("code_verifier") or "").strip()
            if not raw_code or not verifier:
                return _oauth_err("invalid_grant", "code and code_verifier are required.")
            code_hash = _sha256_hex(raw_code)
            code_rec = self._consume_code(code_hash)
            if not code_rec or code_rec["client_id"] != client_id:
                return _oauth_err("invalid_grant", "Invalid or expired authorization code.")
            if code_rec["redirect_uri"] != redirect_uri:
                return _oauth_err("invalid_grant", "redirect_uri mismatch.")
            try:
                computed = _pkce_s256(verifier)
            except UnicodeEncodeError:
                return _oauth_err("invalid_grant", "Invalid code_verifier encoding.")
            if not hmac.compare_digest(computed, code_rec["code_challenge"]):
                return _oauth_err("invalid_grant", "PKCE verification failed.")
            return 200, self._mint_tokens(client_id, code_rec["user_id"], code_rec["scope"])

        if grant_type == "refresh_token":
            raw_refresh = str(params.get("refresh_token") or "").strip()
            if not raw_refresh:
                return _oauth_err("invalid_grant", "refresh_token is required.")
            refresh_hash = _sha256_hex(raw_refresh)
            tok_rec = self._consume_refresh_token(refresh_hash)
            if not tok_rec or tok_rec["client_id"] != client_id:
                return _oauth_err("invalid_grant", "Invalid or expired refresh_token.")
            return 200, self._mint_tokens(client_id, tok_rec["user_id"], tok_rec["scope"])

        if grant_type == "client_credentials":
            owner_uid = client.get("owner_user_id")
            if not client["client_secret_hash"] or not owner_uid:
                return _oauth_err("unauthorized_client", "Client is not authorized for client_credentials.")
            scope = str(params.get("scope") or "mcp:tools").strip() or "mcp:tools"
            return 200, self._mint_tokens(client_id, owner_uid, scope)

        return _oauth_err("unsupported_grant_type", f"Unsupported grant_type: {grant_type}")

    def _consume_code(self, code_hash: str) -> Optional[Dict[str, Any]]:
        now = time.time()
        try:
            from backend.db import tx

            with tx() as conn:
                row = conn.execute(
                    "UPDATE oauth_codes SET used = TRUE "
                    "WHERE code_hash = %s AND used = FALSE AND expires_at > %s "
                    "RETURNING client_id, user_id, redirect_uri, code_challenge, scope",
                    (code_hash, now),
                ).fetchone()
                if row:
                    return {
                        "client_id": row[0],
                        "user_id": row[1],
                        "redirect_uri": row[2],
                        "code_challenge": row[3],
                        "scope": row[4],
                    }
                return None
        except Exception:
            rec = self._codes.get(code_hash)
            if not rec or rec["used"] or rec["expires_at"] <= now:
                return None
            rec["used"] = True
            return rec

    def _consume_refresh_token(self, refresh_hash: str) -> Optional[Dict[str, Any]]:
        now = time.time()
        try:
            from backend.db import tx

            with tx() as conn:
                row = conn.execute(
                    "UPDATE oauth_tokens SET revoked = TRUE "
                    "WHERE refresh_token_hash = %s AND revoked = FALSE AND refresh_expires_at > %s "
                    "RETURNING client_id, user_id, scope",
                    (refresh_hash, now),
                ).fetchone()
                if row:
                    return {"client_id": row[0], "user_id": row[1], "scope": row[2]}
                return None
        except Exception:
            for rec in self._tokens.values():
                if rec["refresh_token_hash"] == refresh_hash and not rec["revoked"] and rec["refresh_expires_at"] > now:
                    rec["revoked"] = True
                    return rec
            return None

    def resolve_access_token(self, token: str) -> Optional[str]:
        raw = str(token or "").strip()
        if not raw:
            return None
        access_hash = _sha256_hex(raw)
        now = time.time()
        try:
            from backend.db import ro

            with ro() as conn:
                row = conn.execute(
                    "SELECT user_id FROM oauth_tokens "
                    "WHERE access_token_hash = %s AND revoked = FALSE AND access_expires_at > %s LIMIT 1",
                    (access_hash, now),
                ).fetchone()
                return row[0] if row else None
        except Exception:
            rec = self._tokens.get(access_hash)
            if rec and not rec["revoked"] and rec["access_expires_at"] > now:
                return rec["user_id"]
            return None


OAUTH_STORE = OAuthStore()

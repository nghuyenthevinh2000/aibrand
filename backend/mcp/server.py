"""Minimal stdlib-only MCP (Model Context Protocol) JSON-RPC 2.0 server over stdio."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import inspect
import json
import os
import sys
from typing import Any, Callable, Dict, Optional, TextIO, Tuple


def _ok(msg_id: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _err(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


@dataclass
class ToolDef:
    name: str
    description: str
    input_schema: Dict[str, Any]
    handler: Callable[..., Any]


# ponytail: stateless Streamable HTTP + stdio transport; add SSE push streams only if server-initiated notifications are needed.
class MCPServer:
    """Minimal JSON-RPC 2.0 MCP server dispatching registered tools."""

    def __init__(self, name: str = "AIBrand", version: str = "0.1.0") -> None:
        self.name = name
        self.version = version
        self._tools: Dict[str, ToolDef] = {}

    def register(
        self,
        name: str,
        description: str,
        input_schema: Dict[str, Any],
        handler: Callable[..., Any],
    ) -> None:
        self._tools[name] = ToolDef(
            name=name,
            description=description,
            input_schema=input_schema,
            handler=handler,
        )

    def handle_message(
        self,
        msg: Any,
        user_id: Optional[str] = None,
        origin: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            msg_id = msg.get("id") if isinstance(msg, dict) else None
            return _err(msg_id, -32600, "Invalid Request")

        method = msg["method"]
        has_id = "id" in msg
        msg_id = msg.get("id")

        if method in ("notifications/initialized", "notifications/cancelled") or not has_id:
            return None

        if method == "initialize":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            client_ver = params.get("protocolVersion")
            icon_base = (origin or os.environ.get("APP_PUBLIC_URL") or "https://aibrand.zen-labs.link").rstrip("/")
            return _ok(
                msg_id,
                {
                    "protocolVersion": client_ver if isinstance(client_ver, str) else "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {
                        "name": self.name,
                        "title": self.name,
                        "version": self.version,
                        "icons": [{"src": f"{icon_base}/favicon.png", "mimeType": "image/png"}],
                    },
                },
            )

        if method == "ping":
            return _ok(msg_id, {})

        if method == "tools/list":
            return _ok(
                msg_id,
                {
                    "tools": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "inputSchema": t.input_schema,
                        }
                        for t in self._tools.values()
                    ]
                },
            )

        if method == "tools/call":
            params = msg.get("params")
            if params is None:
                params = {}
            if not isinstance(params, dict):
                return _err(msg_id, -32602, "Invalid params")
            name = params.get("name")
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            if not isinstance(name, str) or name not in self._tools or not isinstance(arguments, dict):
                return _err(msg_id, -32602, f"Unknown tool or invalid arguments: {name!r}")

            tool = self._tools[name]
            call_args = dict(arguments)
            sig_params = inspect.signature(tool.handler).parameters
            if user_id is not None and "user_id" in sig_params:
                call_args["user_id"] = user_id
            if origin is not None and "origin" in sig_params:
                call_args["origin"] = origin
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    result = tool.handler(**call_args)
                text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
                return _ok(msg_id, {"content": [{"type": "text", "text": text}], "isError": False})
            except Exception as exc:
                return _ok(
                    msg_id,
                    {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True},
                )

        return _err(msg_id, -32601, f"Method not found: {method}")

    def handle_http_body(
        self,
        raw_bytes: bytes,
        auth_header: str = "",
        auth_resolver: Optional[Callable[[str], Optional[str]]] = None,
        origin: Optional[str] = None,
    ) -> Tuple[int, Optional[Any]]:
        resolved_uid: Optional[str] = None
        if auth_resolver is not None:
            token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
            resolved_uid = auth_resolver(token) if token else None
            if not resolved_uid:
                return 401, _err(None, -32001, "Unauthorized")

        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return 400, _err(None, -32700, f"Parse error: {exc}")

        if isinstance(payload, list):
            if not payload:
                return 400, _err(None, -32600, "Invalid Request")
            responses = [
                r
                for r in (self.handle_message(item, user_id=resolved_uid, origin=origin) for item in payload)
                if r is not None
            ]
            return (202, None) if not responses else (200, responses)

        resp = self.handle_message(payload, user_id=resolved_uid, origin=origin)
        return (202, None) if resp is None else (200, resp)

    def run_stdio(self, stdin: Optional[TextIO] = None, stdout: Optional[TextIO] = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for line in in_stream:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                msg = json.loads(stripped)
            except json.JSONDecodeError as exc:
                resp: Optional[Dict[str, Any]] = _err(None, -32700, f"Parse error: {exc}")
            else:
                resp = self.handle_message(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()

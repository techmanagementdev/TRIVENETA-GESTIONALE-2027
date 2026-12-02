"""
MCP (Model Context Protocol) JSON-RPC client for Plaud's remote MCP server
(https://mcp.plaud.ai/mcp).

OAuth tokens from mcp.plaud.ai are meant for this surface — not for the
consumer web API (api.plaud.ai). Official tools (docs.plaud.ai/plaud-mcp-cli/mcp):

  list_files, get_file, get_note, get_transcript, get_current_user, …

Streamable HTTP: initialize → Mcp-Session-Id → notifications/initialized → tools/*.
"""

from __future__ import annotations

import itertools
import json
import logging
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)

MCP_ENDPOINT = "https://mcp.plaud.ai/mcp"
MCP_PROTOCOL_VERSION = "2025-06-18"
_id_counter = itertools.count(1)


class McpAuthError(RuntimeError):
    """Raised when the MCP server rejects the access token (expired/invalid)."""


class McpSessionError(RuntimeError):
    """Raised for non-auth MCP protocol / tool failures."""


def _next_id() -> int:
    return next(_id_counter)


def token_fingerprint(token: Optional[str]) -> str:
    """Short, non-secret fingerprint for correlating a specific token across log
    lines (e.g. "was the token MCP just rejected the one we minted 2s ago, or a
    stale one from earlier?") without ever logging the token itself."""
    t = (token or "").strip()
    if not t:
        return "<empty>"
    return f"len={len(t)}:{t[-8:]}"


def _parse_sse_json(text: str) -> Dict[str, Any]:
    last: Optional[Dict[str, Any]] = None
    for line in text.splitlines():
        if line.startswith("data:"):
            raw = line[len("data:") :].strip()
            if not raw or raw == "[DONE]":
                continue
            last = json.loads(raw)
    if last is None:
        raise McpSessionError("No data frame in SSE response")
    return last


def extract_tool_payload(rpc: Dict[str, Any]) -> Any:
    """Normalize tools/call JSON-RPC result into Python data (dict/list/str)."""
    if not isinstance(rpc, dict):
        return rpc
    if rpc.get("error"):
        err = rpc["error"]
        raise McpSessionError(f"MCP tool error: {err}")
    result = rpc.get("result")
    if result is None:
        return None
    if not isinstance(result, dict):
        return result
    if result.get("isError"):
        raise McpSessionError(f"MCP tool reported error: {result}")
    content = result.get("content")
    if isinstance(content, list):
        texts: List[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text") or ""))
            elif isinstance(block, dict) and "text" in block:
                texts.append(str(block.get("text") or ""))
        joined = "\n".join(t for t in texts if t).strip()
        if not joined:
            return result
        try:
            return json.loads(joined)
        except json.JSONDecodeError:
            # Some servers wrap JSON in a markdown fence
            stripped = joined
            if stripped.startswith("```"):
                lines = stripped.splitlines()
                if lines and lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].strip() == "```":
                    lines = lines[:-1]
                stripped = "\n".join(lines).strip()
                try:
                    return json.loads(stripped)
                except json.JSONDecodeError:
                    return joined
            return joined
    # Structured result without content blocks
    for key in ("structuredContent", "data", "files"):
        if key in result:
            return result[key] if key != "files" else result
    return result


def normalize_file_list(payload: Any) -> List[Dict[str, Any]]:
    """Best-effort extraction of file dicts from list_files tool output."""
    if payload is None:
        return []
    if isinstance(payload, list):
        return [f for f in payload if isinstance(f, dict)]
    if not isinstance(payload, dict):
        return []
    # Official MCP shape (live): {"type":"list","data":[...],"page":1,"page_size":10}
    if payload.get("type") == "list" and isinstance(payload.get("data"), list):
        return [f for f in payload["data"] if isinstance(f, dict)]
    for key in ("files", "data_file_list", "items", "recordings", "data"):
        val = payload.get(key)
        if isinstance(val, list):
            return [f for f in val if isinstance(f, dict)]
        if isinstance(val, dict):
            nested = val.get("files") or val.get("file_list") or val.get("items") or val.get("data")
            if isinstance(nested, list):
                return [f for f in nested if isinstance(f, dict)]
    return []


class PlaudMcpSession:
    """One Streamable-HTTP MCP session bound to a user OAuth access token."""

    def __init__(self, access_token: str, *, timeout: float = 60.0) -> None:
        self.access_token = (access_token or "").strip()
        self._timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None
        self._session_id: Optional[str] = None

    async def __aenter__(self) -> "PlaudMcpSession":
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(self._timeout, connect=15.0))
        await self._initialize()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._client and self._session_id:
            try:
                await self._client.request(
                    "DELETE",
                    MCP_ENDPOINT,
                    headers=self._headers(),
                )
            except Exception:
                logger.debug("Plaud MCP session DELETE ignored", exc_info=True)
        if self._client:
            await self._client.aclose()
            self._client = None

    def _headers(self, *, include_session: bool = True) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        }
        if include_session and self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        return headers

    async def _post_rpc(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        notification: bool = False,
        include_session: bool = True,
    ) -> Dict[str, Any]:
        if not self._client:
            raise McpSessionError("MCP session is not open")
        body: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notification:
            body["id"] = _next_id()
        if params is not None:
            body["params"] = params
        r = await self._client.post(
            MCP_ENDPOINT,
            headers=self._headers(include_session=include_session),
            json=body,
        )
        sid = r.headers.get("mcp-session-id") or r.headers.get("Mcp-Session-Id")
        if sid:
            self._session_id = sid
        if r.status_code == 401:
            # Fingerprint (not the secret itself) so this can be correlated against
            # the "minted new token" log line from the refresh call — same
            # fingerprint rejected within seconds of being freshly issued points at
            # a Plaud-side MCP/OAuth inconsistency; a different/older fingerprint
            # here means our own code handed MCP a stale token (our bug).
            logger.warning(
                "Plaud MCP 401 invalid_token method=%s token_fp=%s body=%s",
                method,
                token_fingerprint(self.access_token),
                r.text[:300],
            )
            raise McpAuthError(r.text)
        if notification and r.status_code in (202, 204):
            return {}
        r.raise_for_status()
        if notification and not (r.content or b"").strip():
            return {}
        content_type = r.headers.get("content-type", "")
        if "text/event-stream" in content_type:
            return _parse_sse_json(r.text)
        if not (r.content or b"").strip():
            return {}
        return r.json()

    async def _initialize(self) -> None:
        rpc = await self._post_rpc(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "osint-political", "version": "1.0"},
            },
            include_session=False,
        )
        if isinstance(rpc, dict) and rpc.get("error"):
            raise McpSessionError(f"MCP initialize failed: {rpc['error']}")
        # Required by Streamable HTTP clients after initialize
        try:
            await self._post_rpc("notifications/initialized", {}, notification=True)
        except Exception:
            logger.debug("Plaud MCP notifications/initialized failed (continuing)", exc_info=True)

    async def list_tools(self) -> Dict[str, Any]:
        return await self._post_rpc("tools/list")

    async def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        rpc = await self._post_rpc(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
        )
        return extract_tool_payload(rpc)


# ---------------------------------------------------------------------------
# Back-compat helpers used by /plaud/oauth/tools
# ---------------------------------------------------------------------------


async def initialize(access_token: str) -> Dict[str, Any]:
    async with PlaudMcpSession(access_token) as session:
        # Session already initialized; re-list tools as a cheap probe
        return await session.list_tools()


async def list_tools(access_token: str) -> Dict[str, Any]:
    async with PlaudMcpSession(access_token) as session:
        return await session.list_tools()


async def call_tool(
    access_token: str, name: str, arguments: Optional[Dict[str, Any]] = None
) -> Any:
    async with PlaudMcpSession(access_token) as session:
        return await session.call_tool(name, arguments)


async def mcp_list_files(
    access_token: str,
    *,
    page: int = 1,
    page_size: int = 30,
    query: Optional[str] = None,
) -> List[Dict[str, Any]]:
    # Plaud MCP schema requires page_size >= 10 (validated live 2026-07-25).
    args: Dict[str, Any] = {
        "page": max(1, page),
        "page_size": max(10, min(int(page_size), 100)),
    }
    if query:
        args["query"] = query
    async with PlaudMcpSession(access_token, timeout=90.0) as session:
        payload = await session.call_tool("list_files", args)
    files = normalize_file_list(payload)
    logger.info("Plaud MCP list_files returned %s file(s)", len(files))
    return files


async def mcp_list_all_files(
    access_token: str,
    *,
    page_size: int = 50,
    max_pages: int = 40,
) -> List[Dict[str, Any]]:
    """Paginate list_files until a short/empty page or max_pages."""
    page_size = max(10, min(int(page_size), 100))
    all_files: List[Dict[str, Any]] = []
    seen: set = set()
    async with PlaudMcpSession(access_token, timeout=120.0) as session:
        for page in range(1, max_pages + 1):
            payload = await session.call_tool(
                "list_files",
                {"page": page, "page_size": page_size},
            )
            batch = normalize_file_list(payload)
            if not batch:
                break
            new = 0
            for f in batch:
                fid = str(f.get("id") or f.get("file_id") or "")
                if not fid or fid in seen:
                    continue
                seen.add(fid)
                all_files.append(f)
                new += 1
            logger.info("Plaud MCP list_files page=%s batch=%s total=%s", page, len(batch), len(all_files))
            if len(batch) < page_size or new == 0:
                break
    return all_files


async def mcp_get_file(access_token: str, file_id: str) -> Dict[str, Any]:
    # Live schema (2026-07-25): required arg is `file_id` (not `id`).
    async with PlaudMcpSession(access_token, timeout=120.0) as session:
        try:
            payload = await session.call_tool("get_file", {"file_id": str(file_id)})
        except McpSessionError:
            payload = await session.call_tool("get_file", {"id": str(file_id)})
    if isinstance(payload, dict):
        return payload
    raise McpSessionError(f"Unexpected get_file payload type: {type(payload)}")


async def mcp_probe(access_token: str, *, attempts: int = 3) -> bool:
    """Return True if the OAuth token can talk to Plaud MCP (list_files or tools/list).

    Retries transient network / session failures; auth failures still return False.
    """
    import asyncio

    last_err: Optional[Exception] = None
    for i in range(max(1, attempts)):
        try:
            async with PlaudMcpSession(access_token, timeout=45.0) as session:
                # Prefer list_files — proves data access, not just handshake
                try:
                    await session.call_tool("list_files", {"page": 1, "page_size": 10})
                    return True
                except McpAuthError:
                    raise
                except Exception as e:
                    logger.debug("Plaud MCP list_files probe failed, trying tools/list: %s", e)
                    await session.list_tools()
                    return True
        except McpAuthError:
            return False
        except Exception as e:
            last_err = e
            logger.debug("Plaud MCP probe attempt %s failed: %s", i + 1, e)
            if i + 1 < attempts:
                await asyncio.sleep(0.8 * (i + 1))
    if last_err:
        logger.debug("Plaud MCP probe failed after %s attempts: %s", attempts, last_err)
    return False

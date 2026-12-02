"""MCP plumbing + Canva steps for the hosted pipeline (ported from process.py).

Imports the heavy MCP SDK + httpx2 at module level; this module is only loaded
lazily by step handlers, so the cheap OAuth/status routes never pay for it.

The SDK's OAuthClientProvider is an httpx2.Auth whose flow BLOCKS waiting for a
browser callback — impossible on serverless, where the callback is a separate
invocation. We reimplement only the thin authorize/token exchange in oauth.py
and plug the saved token in here via CanvaAuth (refresh-on-401).
"""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx2

from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from api import oauth, storage

MCP_SERVER_URL = oauth.MCP_SERVER_URL
TEXT_ELEMENT_ID = "PBVfzX1dkrKygBwq-LBWMJQtKxHTsHQjP"
SLIDE_W, SLIDE_H = 1080, 1440


# --------------------------------------------------------------------------- #
# httpx2.Auth that carries the saved bearer token and refreshes on 401/403
# --------------------------------------------------------------------------- #
class CanvaAuth(httpx2.Auth):
    def __init__(self, base):
        self.base = base
        self._token = None

    async def async_auth_flow(self, request):
        token = self._token or storage.kv_get("oauth:token")
        if not token or not token.get("access_token"):
            raise oauth.NeedsReconnect("Canva is not connected")
        self._token = token
        request.headers["Authorization"] = f"Bearer {token['access_token']}"
        response = yield request
        if response.status_code in (401, 403):
            refreshed = await asyncio.to_thread(oauth.refresh_token, self.base, self._token)
            if not refreshed:
                raise oauth.NeedsReconnect("Canva token expired and could not be refreshed")
            self._token = refreshed
            request.headers["Authorization"] = f"Bearer {refreshed['access_token']}"
            response = yield request
        return response


@asynccontextmanager
async def canva_session(base):
    """Open a client to the Canva MCP server authenticated with the saved token."""
    auth = CanvaAuth(base)
    http_client = httpx2.AsyncClient(auth=auth, follow_redirects=True)
    try:
        transport = streamable_http_client(MCP_SERVER_URL, http_client=http_client)
        async with Client(transport) as client:
            yield client
    finally:
        await http_client.aclose()


# --------------------------------------------------------------------------- #
# MCP plumbing
# --------------------------------------------------------------------------- #
async def call_tool(client, name, arguments):
    result = await client.call_tool(name, arguments)
    if result.isError:
        detail = result.structuredContent or result.content
        raise RuntimeError(f"{name} failed: {json.dumps(detail, default=str)[:500]}")
    return result


def payload(result):
    sc = getattr(result, "structuredContent", None)
    if sc:
        return sc
    text = ""
    for block in getattr(result, "content", []) or []:
        text += getattr(block, "text", "") or ""
    if text.strip():
        try:
            return json.loads(text)
        except Exception:
            return {"_text": text}
    return {}


def deep_find(obj, keys):
    """First value found under any of `keys`, searching nested dicts/lists."""
    if isinstance(obj, dict):
        for k in keys:
            if k in obj:
                return obj[k]
        for v in obj.values():
            found = deep_find(v, keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = deep_find(v, keys)
            if found is not None:
                return found
    return None


# --------------------------------------------------------------------------- #
# Canva steps
# --------------------------------------------------------------------------- #
async def upload_asset(client, url, name):
    data = await call_tool(
        client, "upload-asset-from-url", {"url": url, "name": name},
    )
    asset_id = deep_find(payload(data), ["asset_id", "assetId", "id"])
    if not asset_id:
        raise RuntimeError(
            f"upload-asset-from-url: no asset_id in response: {json.dumps(payload(data), default=str)[:400]}"
        )
    return asset_id


async def copy_design(client, design_id):
    data = await call_tool(client, "copy-design", {"design_id": design_id})
    working = deep_find(payload(data), ["id", "design_id", "designId"])
    if not working:
        raise RuntimeError(f"copy-design: no design id in response: {json.dumps(payload(data), default=str)[:400]}")
    return working


async def start_transaction(client, design_id):
    data = await call_tool(client, "start-editing-transaction", {"design_id": design_id})
    p = payload(data)
    tx_id = deep_find(p, ["transaction_id", "transactionId"])
    pages = deep_find(p, ["pages"])
    if not tx_id or not isinstance(pages, list):
        raise RuntimeError(
            f"start-editing-transaction: missing transaction_id/pages: {json.dumps(p, default=str)[:400]}"
        )
    return tx_id, pages


def page_id_for(pages, index):
    return pages[index - 1]["page_id"]


async def perform_ops(client, tx_id, page_index, pages, operations):
    data = await call_tool(client, "perform-editing-operations", {
        "transaction_id": tx_id,
        "operations": operations,
        "page_index": page_index,
        "pages": pages,
    })
    p = payload(data)
    results = deep_find(p, ["edit_operation_results", "results"])
    if not isinstance(results, list):
        raise RuntimeError(f"perform-editing-operations: no results in response: {json.dumps(p, default=str)[:400]}")
    for r in results:
        if isinstance(r, dict) and r.get("status") not in ("success", "completed", "succeeded"):
            raise RuntimeError(f"edit operation failed: {json.dumps(r, default=str)}")
    new_pages = deep_find(p, ["pages"])
    return new_pages if isinstance(new_pages, list) else pages


async def ensure_png_supported(client, design_id):
    data = await call_tool(client, "get-export-formats", {"design_id": design_id})
    fmts = deep_find(payload(data), ["formats", "export_formats", "exportFormats"])
    if isinstance(fmts, list):
        types = {f.get("type") or f.get("format") for f in fmts if isinstance(f, dict)}
        if types and "png" not in types:
            raise RuntimeError(f"template does not support PNG export (supported: {sorted(types)})")


async def export_page(client, design_id, page_index):
    data = await call_tool(client, "export-design", {
        "design_id": design_id,
        "format": {"type": "png", "pages": [page_index]},
    })
    p = payload(data)
    urls = deep_find(p, ["urls", "url", "download_urls", "downloadUrls"])
    if isinstance(urls, str):
        urls = [urls]
    if not urls:
        raise RuntimeError(f"export-design: no download url in response: {json.dumps(p, default=str)[:400]}")
    async with httpx2.AsyncClient(follow_redirects=True) as hc:
        r = await hc.get(str(urls[0]))
        r.raise_for_status()
        return r.content

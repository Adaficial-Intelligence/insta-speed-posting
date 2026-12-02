#!/usr/bin/env python3
"""Standalone Canva pipeline for Insta Speed Posting.

Drives the Canva MCP server directly over the MCP Python SDK — no Claude Code,
no LLM, no OpenAI key. Flow:

  slides/manifest.json
    -> start a throwaway cloudflared tunnel to the local UI server
    -> OAuth to Canva (first run opens the browser; token cached in canva_oauth.json)
    -> upload every slide image via upload-asset-from-url
    -> copy the template once (the original is never edited)
    -> per slide: edit transaction (full-page photo + optional caption),
       z-order check on the first text slide, commit, export page as PNG
    -> make_zip.py -> output/result.zip
    -> stop the tunnel
"""
import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx2
from pydantic import AnyUrl

from mcp import Client
from mcp.client.auth import AuthorizationCodeResult, OAuthClientProvider, TokenStorage
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

ROOT = Path(__file__).resolve().parent
OUTPUT_DIR = ROOT / "output"

MCP_SERVER_URL = "https://mcp.canva.com/mcp"
CLIENT_NAME = "Insta Speed Posting"
REDIRECT_PORT = 8765
REDIRECT_URI = f"http://127.0.0.1:{REDIRECT_PORT}/callback"
SCOPE = "asset:read asset:write design:content:read design:content:write design:meta:read"
OAUTH_FILE = ROOT / "canva_oauth.json"

# Page-2 caption textbox in the template (confirmed live in prior sessions).
TEXT_ELEMENT_ID = "PBVfzX1dkrKygBwq-LBWMJQtKxHTsHQjP"
SLIDE_W, SLIDE_H = 1080, 1440
LOCAL_PORT = int(os.environ.get("PORT", "8000"))
LOCAL_SERVER = f"http://127.0.0.1:{LOCAL_PORT}"
TUNNEL_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
BUNDLED_TUNNEL = ROOT / "cloudflared-windows-amd64.exe"


# --------------------------------------------------------------------------- #
# OAuth: token persistence + local callback server
# --------------------------------------------------------------------------- #
class FileTokenStorage(TokenStorage):
    """Persists both the OAuth token AND the registered client info.

    Re-using the registered client info matters: without it the provider mints a
    fresh dynamic client registration on every run.
    """

    def __init__(self, path):
        self.path = Path(path)
        self._data = self._load()

    def _load(self):
        if self.path.exists():
            try:
                return json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {}

    def _save(self):
        self.path.write_text(json.dumps(self._data, indent=2), encoding="utf-8")

    async def get_tokens(self):
        t = self._data.get("tokens")
        return OAuthToken.model_validate(t) if t else None

    async def set_tokens(self, tokens):
        self._data["tokens"] = tokens.model_dump(mode="json")
        self._save()

    async def get_client_info(self):
        ci = self._data.get("client_info")
        return OAuthClientInformationFull.model_validate(ci) if ci else None

    async def set_client_info(self, client_info):
        self._data["client_info"] = client_info.model_dump(mode="json")
        self._save()


class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        qs = parse_qs(urlparse(self.path).query)
        self.server.result = AuthorizationCodeResult(
            code=qs.get("code", [None])[0],
            state=qs.get("state", [None])[0],
            iss=qs.get("iss", [None])[0],
        )
        self.server.finished.set()
        body = (
            b"<html><body style='font-family:sans-serif;text-align:center;padding-top:80px'>"
            b"<h1>Insta Speed Posting</h1>"
            b"<p>Canva authorization received. You can close this tab.</p>"
            b"</body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        sys.stderr.write("[oauth] " + (fmt % args) + "\n")


class CallbackServer(ThreadingHTTPServer):
    def __init__(self, port):
        super().__init__(("127.0.0.1", port), CallbackHandler)
        self.result = None
        self.error = None
        self.finished = threading.Event()


async def open_browser(url):
    print(f"\n[oauth] Open this URL in your browser and authorize \"{CLIENT_NAME}\":\n  {url}\n")
    await asyncio.to_thread(webbrowser.open, url)


async def wait_for_callback(*args):
    server = _CALLBACK_SERVER
    while not server.finished.is_set():
        await asyncio.sleep(0.2)
    if server.error:
        raise server.error
    return server.result


_CALLBACK_SERVER = None  # set in run_canva before OAuth starts


# --------------------------------------------------------------------------- #
# cloudflared tunnel
# --------------------------------------------------------------------------- #
def find_tunnel_binary():
    if BUNDLED_TUNNEL.exists():
        return str(BUNDLED_TUNNEL)
    return "cloudflared"


async def start_tunnel(local_url):
    cmd = [find_tunnel_binary(), "tunnel", "--url", local_url]
    print("[tunnel] starting cloudflared: " + " ".join(cmd))
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    lines = []

    async def drain():
        while True:
            line = await proc.stderr.readline()
            if not line:
                break
            lines.append(line.decode(errors="ignore"))

    drainer = asyncio.create_task(drain())
    deadline = time.monotonic() + 30
    url = None
    while time.monotonic() < deadline:
        for line in lines:
            m = TUNNEL_URL_RE.search(line)
            if m:
                url = m.group(0)
                break
        if url:
            break
        if proc.returncode is not None:
            break
        await asyncio.sleep(0.2)
    if not url:
        proc.kill()
        await drainer
        raise RuntimeError(
            "cloudflared did not produce a tunnel URL (is it installed? "
            "Install it with: winget install --id Cloudflare.cloudflared)"
        )
    print(f"[tunnel] public URL: {url}")
    return proc, url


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
async def upload_asset(client, tunnel_url, filename, name):
    data = await call_tool(
        client, "upload-asset-from-url",
        {"url": f"{tunnel_url}/slides/{filename}", "name": name},
    )
    asset_id = deep_find(payload(data), ["asset_id", "assetId", "id"])
    if not asset_id:
        raise RuntimeError(f"upload-asset-from-url: no asset_id in response: {json.dumps(payload(data), default=str)[:400]}")
    return asset_id


async def copy_design(client, design_id):
    data = await call_tool(client, "copy-design", {"design_id": design_id})
    working = deep_find(payload(data), ["id", "design_id", "designId"])
    if not working:
        raise RuntimeError(f"copy-design: no design id in response: {json.dumps(payload(data), default=str)[:400]}")
    print(f"[canva] working design: {working} (original {design_id} untouched)")
    return working


async def start_transaction(client, design_id):
    data = await call_tool(client, "start-editing-transaction", {"design_id": design_id})
    p = payload(data)
    tx_id = deep_find(p, ["transaction_id", "transactionId"])
    pages = deep_find(p, ["pages"])
    if not tx_id or not isinstance(pages, list):
        raise RuntimeError(f"start-editing-transaction: missing transaction_id/pages: {json.dumps(p, default=str)[:400]}")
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


async def fetch_thumbnail(client, tx_id, page_index, dest):
    data = await call_tool(client, "get-design-thumbnail", {"transaction_id": tx_id, "page_index": page_index})
    p = payload(data)
    url = deep_find(p, ["url", "thumbnail_url", "thumbnailUrl", "image_url"])
    if url and str(url).startswith("http"):
        async with httpx2.AsyncClient(follow_redirects=True) as hc:
            r = await hc.get(str(url))
            r.raise_for_status()
            Path(dest).write_bytes(r.content)
        return True
    b64 = deep_find(p, ["data", "image", "base64"])
    if b64 and isinstance(b64, str) and b64.startswith("data:"):
        Path(dest).write_bytes(base64.b64decode(b64.split(",", 1)[1]))
        return True
    print(f"[warn] get-design-thumbnail: no downloadable image in response ({json.dumps(p, default=str)[:300]})")
    return False


async def ensure_png_supported(client, design_id):
    try:
        data = await call_tool(client, "get-export-formats", {"design_id": design_id})
        fmts = deep_find(payload(data), ["formats", "export_formats", "exportFormats"])
        if isinstance(fmts, list):
            types = {f.get("type") or f.get("format") for f in fmts if isinstance(f, dict)}
            if types and "png" not in types:
                raise RuntimeError(f"template does not support PNG export (supported: {sorted(types)})")
    except RuntimeError:
        raise
    except Exception as e:
        print(f"[warn] could not verify PNG export support: {e}")


async def export_page(client, design_id, page_index, dest):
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
        Path(dest).write_bytes(r.content)
    print(f"[export] {Path(dest).name}")


# --------------------------------------------------------------------------- #
# Z-order check + zip
# --------------------------------------------------------------------------- #
def confirm_zorder():
    while True:
        ans = input(
            "[check] Open the saved thumbnail. If the caption text is READABLE above the photo, "
            "press Enter. If the photo covers the caption, type 'abort': "
        ).strip().lower()
        if ans in ("", "ok", "yes", "y", "continue"):
            return True
        if ans == "abort":
            return False
        print("    (press Enter to continue, or type 'abort')")


def make_zip():
    subprocess.run([sys.executable, str(ROOT / "make_zip.py")], check=True)


# --------------------------------------------------------------------------- #
# Main flow
# --------------------------------------------------------------------------- #
async def run_canva(slides, design_id, tunnel_url):
    global _CALLBACK_SERVER
    storage = FileTokenStorage(OAUTH_FILE)
    _CALLBACK_SERVER = CallbackServer(REDIRECT_PORT)
    threading.Thread(target=_CALLBACK_SERVER.serve_forever, daemon=True).start()

    oauth = OAuthClientProvider(
        server_url=AnyUrl(MCP_SERVER_URL),
        client_metadata=OAuthClientMetadata(
            client_name=CLIENT_NAME,
            redirect_uris=[AnyUrl(REDIRECT_URI)],
            scope=SCOPE,
        ),
        storage=storage,
        redirect_handler=open_browser,
        callback_handler=wait_for_callback,
    )
    http_client = httpx2.AsyncClient(auth=oauth, follow_redirects=True)
    try:
        transport = streamable_http_client(MCP_SERVER_URL, http_client=http_client)
        async with Client(transport) as client:
            await client.list_tools()  # forces OAuth now if no cached token
            print("[canva] connected")

            asset_ids = []
            for i, s in enumerate(slides, 1):
                print(f"[upload] {i}/{len(slides)} {s['image']}")
                asset_ids.append(await upload_asset(client, tunnel_url, s["image"], f"isp-slide-{i:02d}"))

            working = await copy_design(client, design_id)
            await ensure_png_supported(client, working)

            first_text_checked = False
            for i, s in enumerate(slides, 1):
                has_text = bool((s.get("text") or "").strip())
                page_index = 2 if has_text else 1
                print(f"[slide {i}/{len(slides)}] {'page 2 (text)' if has_text else 'page 1'}")

                tx_id, pages = await start_transaction(client, working)
                try:
                    operations = [{
                        "type": "insert_fill",
                        "page_id": page_id_for(pages, page_index),
                        "asset_type": "image",
                        "asset_id": asset_ids[i - 1],
                        "alt_text": f"Insta post {i}",
                        "top": 0, "left": 0, "width": SLIDE_W, "height": SLIDE_H,
                    }]
                    if has_text:
                        operations.append({
                            "type": "replace_text",
                            "element_id": TEXT_ELEMENT_ID,
                            "text": s["text"],
                        })

                    pages = await perform_ops(client, tx_id, page_index, pages, operations)

                    if has_text and not first_text_checked:
                        first_text_checked = True
                        zcheck = os.path.join(tempfile.gettempdir(), "canva_zorder_check.png")
                        if await fetch_thumbnail(client, tx_id, 2, zcheck):
                            print(f"[check] thumbnail saved to:\n  {zcheck}\n  Open it to confirm the caption text sits ABOVE the photo.")
                        if not await asyncio.to_thread(confirm_zorder):
                            await call_tool(client, "cancel-editing-transaction", {"transaction_id": tx_id})
                            print(
                                "[abort] The full-page photo covers the caption text. "
                                "Fix the template (bring the caption text box to the front) then re-run."
                            )
                            return

                    await call_tool(client, "commit-editing-transaction", {"transaction_id": tx_id})
                except Exception:
                    try:
                        await call_tool(client, "cancel-editing-transaction", {"transaction_id": tx_id})
                    except Exception:
                        pass
                    raise

                await export_page(client, working, page_index, OUTPUT_DIR / f"slide_{i:02d}.png")
    finally:
        await http_client.aclose()
        _CALLBACK_SERVER.shutdown()


async def main():
    OUTPUT_DIR.mkdir(exist_ok=True)

    manifest_path = ROOT / "slides" / "manifest.json"
    if not manifest_path.exists():
        print("[error] No saved slides. Start the UI (python server.py), add slides, then click 'Save slides'.")
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    slides = manifest.get("slides") or []
    if not slides:
        print("[error] slides/manifest.json has no slides. Nothing to do.")
        return
    for s in slides:
        if not (ROOT / "slides" / s["image"]).is_file():
            print(f"[error] Missing image file slides/{s['image']}. Re-save the slides in the UI.")
            return

    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    design_id = cfg["template"]["design_id"]

    try:
        async with httpx2.AsyncClient(timeout=3) as hc:
            await hc.get(f"{LOCAL_SERVER}/api/status")
    except Exception:
        print(f"[error] Local server not reachable at {LOCAL_SERVER}. Start it with: python server.py")
        return

    tunnel_proc = None
    try:
        tunnel_proc, tunnel_url = await start_tunnel(LOCAL_SERVER)
        await run_canva(slides, design_id, tunnel_url)
        print("[done] all slides exported; building zip")
        make_zip()
        print(f"[done] Finished. Download output/result.zip from the UI.")
    except KeyboardInterrupt:
        print("\n[interrupted]")
    except Exception as e:
        print(f"[error] {e}")
    finally:
        if tunnel_proc and tunnel_proc.returncode is None:
            tunnel_proc.kill()
            print("[tunnel] stopped")


if __name__ == "__main__":
    asyncio.run(main())

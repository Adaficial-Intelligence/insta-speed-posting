# Insta Speed Posting — Standalone Canva pipeline (no Claude Code)

## Context

The tool is built and working except the middle step: after the user saves slides in the local UI (`server.py`), the Canva work (upload → copy template → insert photos → export) is currently driven by **Claude Code + the Canva MCP**. The user wants that removed: **no Claude Code involvement at all**. A standalone Python script (`process.py`) using the official **MCP Python SDK** (`modelcontextprotocol` package, current v2.x) will drive the Canva MCP server directly — deterministically, no LLM, no OpenAI key. The SDK has a first-class OAuth client (browser auth-code + PKCE + dynamic client registration + token refresh), which the user approved via AskUserQuestion ("MCP Python SDK (Recommended)").

Everything else stays: `server.py` (UI + image host for the tunnel), `make_zip.py`, `ui/`, `config.json` (template `DAHTe8nzxos`).

Template facts confirmed live in prior sessions:
- `fills[]` is **empty** — no image placeholders. Page 1 is empty; page 2 has one text box (`element_id PBVfzX1dkrKygBwq-LBWMJQtKxHTsHQjP`).
- So we use **`insert_fill`** (insert the uploaded image as a new full-page element) and **`replace_text`** for captions. `page_index` is 1-based.
- Layout (user-confirmed): **full-page photo (1080×1440) behind the caption text box**; textless slides → full-page photo on page 1; text slides → full-page photo on page 2 + replace caption text.

## New file: `process.py` (the driver)

A single deterministic Python script. Flow:

1. **Load state**: read `slides/manifest.json` (`{"slides": [{"image", "text"|null}...]}`). Abort with a clear message if missing/empty.
2. **Start cloudflared tunnel** to the local server: subprocess `cloudflared tunnel --url http://127.0.0.1:8000`, parse the `https://[a-z0-9-]+.trycloudflare.com` public URL from stderr. This exposes `GET /slides/*` so Canva can fetch each image.
3. **OAuth to the Canva MCP** (first run only; token cached): build the OAuth flow with `mcp.client.auth`:
   - `OAuthClientProvider(server_url=AnyUrl("https://mcp.canva.com/mcp"), client_metadata=OAuthClientMetadata(client_name="Insta Speed Posting", redirect_uris=[AnyUrl("http://127.0.0.1:<port>/callback")], scope=...), storage=<file-backed>, redirect_handler=webbrowser.open, callback_handler=<stdlib HTTP server on 127.0.0.1 that returns AuthorizationCodeResult(code, state, iss)>)`, attached as the auth hook on `httpx2.AsyncClient(auth=oauth, follow_redirects=True)`.
   - **Token persistence** (`canva_oauth.json`, gitignored): a small `TokenStorage` implementation saving both the `OAuthTokens` AND the `OAuthClientInformationFull` (otherwise a fresh dynamic registration is minted on every run). On later runs, reuse cached tokens; the provider silently refreshes when expired.
   - The `scope` value is a runtime unknown — start with the SDK default; if the server rejects with a scope error, adjust to the value Canva's server advertises (read the server's OAuth metadata / authorization error on first run).
4. **Connect**: `streamable_http_client("https://mcp.canva.com/mcp", http_client=client)` → `mcp.client.Client(transport)` → `await client.session()` / `initialize()`.
5. **Upload each slide image**: for every slide, `tools/call upload-asset-from-url` with the tunneled URL `<base>/slides/<image>` and a unique `name`. Collect the returned `asset_id`s (poll/complete if the tool returns a job).
6. **Copy the template once**: `copy-design` on `DAHTe8nzxos` → reusable **working_design_id**. The original is never edited.
7. **Per slide** (in manifest order), on `working_design_id`:
   - `start-editing-transaction`.
   - `perform-editing-operations` with `page_index` = target page (1 for textless, 2 for text):
     - `insert_fill` op: `{type, page_id, asset_type: "image", asset_id, alt_text}` with `top:0, left:0, width:1080, height:1440` (page_id from the transaction's `pages[]` matching the target page_index).
     - If the slide has text: also `replace_text` on the page-2 textbox element (`PBVfzX1dkrKygBwq-LBWMJQtKxHTsHQjP`).
   - **Z-order check on slide #1**: after inserting, call `get-design-thumbnail` on page 2 and confirm the photo sits BEHIND the caption text. There is no z-order API — if the photo covers the text, stop and ask the user (the fix would be a template tweak). Confirm once before batch-committing.
   - Verify every `edit_operation_results[].status == "success"`; if any fail, `cancel-editing-transaction` and retry that slide with a fresh transaction.
   - `commit-editing-transaction`.
   - `export-design` with `format {type: "png", pages: [targetPage]}` → poll the export job → download the signed URL to `output/slide_NN.png` (NN = slide order number).
8. **Zip**: run `make_zip.py` → `output/result.zip`.
9. **Cleanup**: kill the cloudflared subprocess; optionally delete uploaded assets (`delete-asset`) — skip by default, keep it simple.

Script structure: async `main()`, friendly console progress ("Uploading slide 3/12…"), and clear error handling that cancels the open transaction on failure. Stdlib only, plus the `mcp` package.

## Supporting changes

- **`requirements.txt`** (new): `mcp>=2.0`.
- **`.gitignore`**: add `canva_oauth.json` (and `*.pyc` if needed).
- **`README.md`**: rewrite — remove all Claude Code / `/mcp` instructions; document `pip install -r requirements.txt`, `python server.py`, upload slides, then `python process.py` (first run opens a browser OAuth against Canva), download `result.zip`.
- **`PERMISSIONS.md`**: add rows — (a) `pip install -r requirements.txt` (adds the `mcp` package — project was previously stdlib-only), (b) run `python process.py` (starts a cloudflared tunnel + drives the Canva MCP), (c) standalone Canva browser OAuth approval for the script, (d) mark the Claude Code `/mcp` row as superseded.
- **`.mcp.json`**: no longer needed by the new flow — leave it (harmless; Claude Code may still be used for other tasks).

## Runtime unknowns (verify on first real run)

- **Canva MCP OAuth**: whether the server supports dynamic client registration (strongly assumed yes — Claude Code connected via browser-only auth), and the exact `scope` string it wants. Read the server's OAuth metadata + any authorization error on first run and adjust.
- **Z-order**: inserted full-page photo vs. the existing caption textbox on page 2 (no z-order API) — verified empirically via thumbnail on the first text slide before batch-committing.
- **insert_fill width/height/position**: 1080×1440 full-page at top:0, left:0 may need a `resize_element`/`position_element` follow-up if the insert defaults differ; adjust based on the thumbnail.

## Verification

1. `! pip install -r requirements.txt` (user runs; Bash hangs in this session).
2. `! python server.py`; open http://127.0.0.1:8000; upload 2–3 test images (one with text, one without); Save slides.
3. `! python process.py` → first run opens the browser OAuth against Canva; approve. Watch console: tunnel starts, slides upload, design copies, per-slide edit transactions run, exports land in `output/`.
4. Confirm the thumbnail check on slide #1 (photo behind caption on page 2).
5. Open the UI → Download `result.zip`; unzip and visually verify each slide's photo + caption in order.
6. Confirm the original template `DAHTe8nzxos` is untouched (only the copy was edited).
7. Re-run `python process.py` with no new slides → clean no-op or clear "no slides" message.

# Permissions asked

Per the project CLAUDE.md, every permission request is logged here: (i) the permission asked, (ii) why it was asked.

| # | Permission | Why | Status |
|---|------------|-----|--------|
| 1 | Run `python server.py` | Serve the upload UI locally and host the saved slide images so the Canva MCP can fetch them. | asked |
| 2 | Run `cloudflared tunnel --url http://127.0.0.1:8000` | The Canva MCP only accepts asset uploads from a public HTTPS URL; the tunnel exposes the local `slides/` images to it for the duration of processing. | asked |
| 3 | Authenticate the Canva MCP via `/mcp` (browser OAuth) | Grants Claude Code access to the user's Canva account to run the upload/copy/edit/export tools. | granted (2026-08-28) — **superseded** by #6 |
| 4 | Install `cloudflared` (Cloudflare tunnel client) | Exposes the local `slides/` images via a public HTTPS URL so the Canva MCP's `upload-asset-from-url` can fetch them during processing. | asked |
| 5 | Run `pip install -r requirements.txt` | Adds the `mcp` package (MCP Python SDK) — the project was previously stdlib-only; `process.py` needs it to drive the Canva MCP directly. | asked |
| 6 | Authenticate Canva via the standalone browser OAuth launched by `python process.py` | Grants the **script** (not Claude Code) access to the user's Canva account to run the upload/copy/edit/export tools; token cached in `canva_oauth.json`. | asked |
| 7 | Run `python process.py` | Starts a throwaway `cloudflared` tunnel to `http://127.0.0.1:8000` and drives the Canva MCP end-to-end (upload → copy → edit → export → zip). | asked |

Notes:
- The tunnel is throwaway and is stopped after processing; the images exposed are the user's own content, destined for Instagram anyway.
- All Canva edits happen on a **copy** of the template, never the user's original design.
- `process.py` replaces the Claude Code `/mcp` flow entirely (row 3); the script now owns the tunnel, OAuth, and all Canva tool calls.

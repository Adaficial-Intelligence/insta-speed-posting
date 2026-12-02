# Insta Speed Posting

Bulk-compose Instagram posts: upload a sequence of HD images (each with an optional caption), drop each photo into a branded Canva layout, and download the finished posts as one zip — in your order.

Everything runs from a **browser**. There is no local execution, no terminal, no server to keep running on your computer.

## How it works

1. The app is **hosted on Vercel**. You open its URL in any browser.
2. The page collects your slides: images in order + an optional caption per slide. Your images are uploaded straight to your **Vercel Blob** storage from the browser (they don't pass through the app server).
3. The server drives the **official Canva MCP** to:
   - copy your template (your original design is never touched),
   - insert each photo full-page (1080×1440) onto the right page,
   - overlay the caption on the page-2 text box when a slide has text,
   - export each finished page as a PNG.
4. You **download `result.zip`** — one image per slide, in your order.

Each step of the pipeline runs as its own short server call, chained together by **QStash** (Upstash's job queue). This fits inside Vercel's per-call time limit, which a single long-running script could not.

Slides **without** a caption use **page 1** of the template (photo only). Slides **with** a caption use **page 2** (photo + caption text).

## Prerequisites

- A **Vercel account** (free Hobby tier is fine) with the Vercel CLI installed.
- Two Vercel services linked to the project: **KV** (state) and **Blob** (files).
- An **Upstash QStash** account (free tier) for the job queue.
- A **Canva account** and access to the Canva MCP (one-time waitlist approval, see below).

## One-time setup

### 1. Configure the template

`config.json` is the template source:

```json
{
  "template": {
    "design_id": "DAHTe8nzxos",
    "design_url": "https://www.canva.com/design/DAHTe8nzxos/3981zT5V_vg3yBt9UO-N8w/edit"
  },
  "export": { "format": "png" }
}
```

It must point at the Canva design you want used as the layout. It needs 2 pages:

- **Page 1** — used for caption-less slides.
- **Page 2** — has an editable text box; used for slides with captions.

Want to use a different design? Replace `design_id` / `design_url` with yours.

### 2. Deploy

```bash
npm i -g vercel          # install the CLI once
vercel login
vercel link
vercel deploy --prod
```

You now have a stable public URL: `https://{project}.vercel.app`.

### 3. Apply to the Canva redirect waitlist (the blocker)

Canva only allows the OAuth login page to send you back to a **pre-approved URL**. Approval is via a human-reviewed waitlist form — there's no self-serve switch.

Submit this URL to the **Canva MCP waitlist**:

```
https://{project}.vercel.app/api/canva/callback
```

Until it's approved, the "Connect Canva" step will fail, so do this as soon as you have the deployed URL. Everything downstream depends on it.

### 4. Create the storage services and set secrets

Create a KV store and a Blob store in the Vercel dashboard (or via `vercel kv store create` / `vercel blob store create`) and link them to the project. Then set these environment variables in the Vercel dashboard (Project → Settings → Environment Variables):

| Variable | Where it comes from |
|---|---|
| `APP_URL` | `https://{project}.vercel.app` |
| `KV_REST_API_URL` | Vercel KV — "Connect Store" → REST API |
| `KV_REST_API_TOKEN` | Vercel KV — "Connect Store" → REST API |
| `BLOB_READ_WRITE_TOKEN` | Vercel Blob — "Connect Store" |
| `QSTASH_TOKEN` | Upstash QStash dashboard |

`APP_URL` must match the deployed domain exactly — it's used to build the OAuth redirect URL that Canva approved.

## Use the app

1. Open `https://{project}.vercel.app` in your browser.
2. Click **Connect Canva** and approve access in the Canva pop-up. The token is stored server-side, so you only do this once.
3. **Add your HD images in posting order** — drag-and-drop or browse. Each thumbnail gets an optional **caption** field. Drag thumbnails to reorder.
4. Click **Create posts**.
5. On the **first captioned slide**, a preview of the finished layout appears. **Approve** to continue or **Abort** to stop. Later captioned slides don't pause again.
6. When the job finishes, **download `result.zip`**. Unzip and check each image shows the right photo — and the right caption — in your order.

## Project layout

```
insta-speed-posting/
├── api/
│   ├── index.py         # Flask app: all HTTP routes
│   ├── pipeline.py      # job step state machine (init / slide / finalize)
│   ├── canva_client.py  # Canva MCP client + DIY OAuth (PKCE, CIMD)
│   ├── oauth.py         # OAuth URL building, token exchange, client metadata
│   └── storage.py       # Vercel KV + Blob + QStash helpers
├── public/              # the browser UI (index.html, app.js, styles.css)
├── tests/               # pytest suite for the pure helpers
├── config.json          # Canva template design + export format
├── vercel.json          # rewrites /api/* to the Flask app
├── requirements.txt     # Flask, MCP SDK, storage clients
└── .env.example         # the environment variables the app needs
```

## Notes

- **Single-user.** One global Canva connection is stored server-side; the app is built for one person.
- All Canva edits happen on a **copy** of your template — the original design is never modified.
- The layout check is **commit-then-review**: the first captioned slide is saved before you approve it, so approving just continues the job. If you abort, the copy is discarded and the job stops.
- `page_index` in Canva is 1-based: page 1 = slide without text, page 2 = slide with text.
- Rate limits (~30 uploads/min, ~20 exports/min) are fine for typical batches.

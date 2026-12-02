"""Job step machine for the hosted pipeline.

Each step runs in its own serverless invocation, chained by Upstash QStash so a
step can never die silently at the 60s cutoff without the next one firing. The
browser never talks to Canva; it only polls the job record in KV.

Lifecycle: queued -> processing -> awaiting_zcheck -> (approve) processing -> done
                                            \-> aborted
Any step failure -> failed (QStash retries; a retried slide is safe when the
prior attempt never uploaded an asset, otherwise we restart from a fresh copy).

Z-order is commit-then-review: the first captioned slide is committed and
exported, and the chain PAUSES so the human can approve that layout before any
more pages are built. Approve resumes; abort marks the job aborted.
"""

import asyncio
import datetime
import io
import json
import os
import uuid
import zipfile

from api import canva_client as cc
from api import oauth, storage

MAX_SLIDES = 50


# --------------------------------------------------------------------------- #
# Job creation
# --------------------------------------------------------------------------- #
def new_job(slides):
    """Persist a new job record from normalized slide dicts; return the job."""
    if not slides or len(slides) > MAX_SLIDES:
        raise ValueError(f"need between 1 and {MAX_SLIDES} slides")
    with open(_config_path()) as fh:
        template_design_id = json.load(fh)["template"]["design_id"]
    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "status": "queued",
        "template_design_id": template_design_id,
        "slides": [
            {
                "index": i,
                "image_url": s["image_url"],
                "caption": (s.get("caption") or "").strip(),
                "status": "pending",
            }
            for i, s in enumerate(slides)
        ],
        "current_step": "init",
        "zcheck": None,
        "error": None,
        "created_at": _now(),
        "updated_at": _now(),
    }
    _save(job)
    return job


def _config_path():
    return os.path.join(os.path.dirname(__file__), "..", "config.json")


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# --------------------------------------------------------------------------- #
# Pure helpers (unit-tested)
# --------------------------------------------------------------------------- #
def advance_after_slide(slide_count, index, has_caption, zcheck_pending):
    """(next_step, next_index) after slide `index` succeeds.

    zcheck_pending is True once a review has already been approved, so later
    captioned slides flow straight on instead of re-pausing.
    """
    if has_caption and not zcheck_pending:
        return ("zcheck", None)
    if index + 1 >= slide_count:
        return ("finalize", None)
    return ("slide", index + 1)


def build_zip(entries):
    """entries: list of (arcname, bytes). Returns zip bytes preserving order."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


# --------------------------------------------------------------------------- #
# Step worker entrypoint (sync; called by Flask, run by QStash)
# --------------------------------------------------------------------------- #
def run_step(job_id, step, index=None):
    job = storage.kv_get(f"job:{job_id}")
    if not job or job.get("status") in ("done", "aborted"):
        return  # terminal jobs ignore late/stray calls
    if step == "slide":
        if index is None or not (0 <= index < len(job["slides"])):
            return
        slide = job["slides"][index]
        if slide.get("status") == "done":
            return  # idempotent re-POST
        if slide.get("status") == "failed" and slide.get("asset_id"):
            # Prior attempt got as far as inserting an asset: the working copy
            # may be dirty. Restart from a fresh copy rather than reuse it.
            _restart_from_copy(job)
            return

    job["status"] = "processing"
    job["current_step"] = step
    job["error"] = None
    _save(job)
    try:
        asyncio.run(_run_async(job_id, step, index))
    except oauth.NeedsReconnect as e:
        job = _load(job_id)
        job["status"] = "failed"
        job["error"] = f"Canva disconnected - reconnect it, then retry: {e}"
        _save(job)
    except Exception as e:
        job = _load(job_id)
        if step == "slide":
            slide = job["slides"][index]
            slide["status"] = "failed"
            slide["error"] = str(e)
        job["status"] = "failed"
        job["error"] = str(e)
        _save(job)
        raise  # let QStash retry (idempotent per the guards above)


def _restart_from_copy(job):
    """Recover from a possibly-dirty working copy: copy fresh, replay all slides."""
    job["status"] = "queued"
    job["current_step"] = "init"
    job["error"] = None
    job.pop("working_design_id", None)
    for slide in job["slides"]:
        slide["status"] = "pending"
        slide["asset_id"] = None
        slide["png_url"] = None
        slide["error"] = None
    _save(job)
    storage.enqueue_step(job["id"], "init")


# --------------------------------------------------------------------------- #
# Z-order review (browser Approve / Abort)
# --------------------------------------------------------------------------- #
def approve_job(job_id):
    job = _load(job_id)
    if job.get("status") != "awaiting_zcheck":
        return False, "job is not awaiting review"
    zc = job.get("zcheck") or {}
    idx = zc.get("slide_index")
    job["status"] = "processing"
    job["current_step"] = "slide"
    _save(job)
    if idx is None or idx + 1 >= len(job["slides"]):
        storage.enqueue_step(job_id, "finalize")
    else:
        storage.enqueue_step(job_id, "slide", index=idx + 1)
    return True, "ok"


def abort_job(job_id):
    job = _load(job_id)
    if job.get("status") != "awaiting_zcheck":
        return False, "job is not awaiting review"
    job["status"] = "aborted"
    job["error"] = "aborted by user"
    _save(job)
    return True, "ok"


# --------------------------------------------------------------------------- #
# Async step cores (one per step kind)
# --------------------------------------------------------------------------- #
async def _run_async(job_id, step, index):
    if step == "init":
        await _init(job_id)
    elif step == "slide":
        await _slide(job_id, index)
    elif step == "finalize":
        await _finalize(job_id)


async def _init(job_id):
    base = storage.base_url()
    job = _load(job_id)
    async with cc.canva_session(base) as client:
        if not job.get("working_design_id"):
            job["working_design_id"] = await cc.copy_design(client, job["template_design_id"])
            _save(job)
        await cc.ensure_png_supported(client, job["working_design_id"])
    storage.enqueue_step(job_id, "slide", index=0)


async def _slide(job_id, index):
    base = storage.base_url()
    job = _load(job_id)
    slide = job["slides"][index]
    has_caption = bool(slide.get("caption"))
    page_index = 2 if has_caption else 1
    working = job["working_design_id"]

    async with cc.canva_session(base) as client:
        slide["asset_id"] = await cc.upload_asset(
            client, slide["image_url"], f"insta-{index + 1}"
        )
        _save(job)
        tx_id, pages = await cc.start_transaction(client, working)
        operations = [
            {
                "type": "insert_fill",
                "page_id": cc.page_id_for(pages, page_index),
                "asset_type": "image",
                "asset_id": slide["asset_id"],
                "alt_text": f"Insta post {index + 1}",
                "top": 0,
                "left": 0,
                "width": cc.SLIDE_W,
                "height": cc.SLIDE_H,
            }
        ]
        if has_caption:
            operations.append(
                {"type": "replace_text", "element_id": cc.TEXT_ELEMENT_ID, "text": slide["caption"]}
            )
        try:
            await cc.perform_ops(client, tx_id, page_index, pages, operations)
            await cc.call_tool(client, "commit-editing-transaction", {"transaction_id": tx_id})
        except Exception:
            try:
                await cc.call_tool(client, "cancel-editing-transaction", {"transaction_id": tx_id})
            except Exception:
                pass
            raise
        png = await cc.export_page(client, working, page_index)

    slide["png_url"] = await storage.blob_put(
        f"exports/{job_id}/slide_{index + 1:02d}.png", png, "image/png"
    )
    slide["status"] = "done"
    _save(job)

    next_step, next_index = advance_after_slide(
        len(job["slides"]), index, has_caption, bool(job.get("zcheck"))
    )
    if next_step == "zcheck":
        job["status"] = "awaiting_zcheck"
        job["zcheck"] = {"slide_index": index, "png_url": slide["png_url"]}
        _save(job)
        return  # chain pauses until the human reviews this layout
    storage.enqueue_step(job_id, next_step, index=next_index)


async def _finalize(job_id):
    job = _load(job_id)
    entries = []
    for i, slide in enumerate(job["slides"]):
        if not slide.get("png_url"):
            raise RuntimeError(f"slide {i + 1} has no exported PNG")
        r = await asyncio.to_thread(_download, slide["png_url"])
        entries.append((f"slide_{i + 1:02d}.png", r))
    zbytes = build_zip(entries)
    job["result_url"] = await storage.blob_put(
        f"results/{job_id}/result.zip", zbytes, "application/zip"
    )
    job["status"] = "done"
    job["current_step"] = "finalize"
    _save(job)


def _download(url):
    import requests

    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    return resp.content


# --------------------------------------------------------------------------- #
# KV helpers
# --------------------------------------------------------------------------- #
def _load(job_id):
    job = storage.kv_get(f"job:{job_id}")
    if not job:
        raise RuntimeError(f"job {job_id} not found")
    return job


def _save(job):
    job["updated_at"] = _now()
    storage.kv_set(f"job:{job['id']}", job)

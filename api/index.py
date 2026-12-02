"""Flask entrypoint for the hosted Insta Speed Posting app.

Vercel rewrites every `/api/*` request to this module and passes the ORIGINAL
path, so every route here is prefixed with `/api`. Static assets live in
`public/` and are served by Vercel without touching this app.

Only `api.pipeline` is imported lazily (inside handlers that need it) because
pipeline -> canva_client pulls in the heavy MCP SDK; the OAuth/status/upload
routes stay cold-start cheap.
"""

from flask import Flask, jsonify, redirect, request

from api import oauth, storage

app = Flask(__name__)


# --------------------------------------------------------------------------- #
# Canva connection (browser -> our app -> Canva AS)
# --------------------------------------------------------------------------- #
@app.get("/api/canva/status")
def canva_status():
    return jsonify({"connected": bool(storage.kv_get("oauth:token"))})


@app.get("/api/canva/connect")
def canva_connect():
    base = storage.base_url()
    if not base:
        return _err("APP_URL is not configured")
    state = secrets_token()
    verifier, challenge = oauth.pkce_pair()
    storage.kv_set(f"oauth:state:{state}", verifier, ttl=600)
    return redirect(oauth.build_authorize_url(base, state, challenge))


@app.get("/api/canva/callback")
def canva_callback():
    code = request.args.get("code")
    state = request.args.get("state", "")
    verifier = storage.kv_get(f"oauth:state:{state}")
    if not code or not verifier:
        return _err("Canva login failed - please try connecting again", status=400)
    base = storage.base_url()
    oauth.exchange_code(base, code, verifier)
    storage.kv_del(f"oauth:state:{state}")
    return redirect("/")


@app.get("/api/canva/client-metadata")
def canva_client_metadata():
    base = storage.base_url()
    if not base:
        return _err("APP_URL is not configured")
    return jsonify(oauth.client_metadata_doc(base))


# --------------------------------------------------------------------------- #
# Jobs
# --------------------------------------------------------------------------- #
@app.post("/api/jobs")
def create_job():
    from api import pipeline

    body = request.get_json(silent=True) or {}
    raw = body.get("slides")
    if not isinstance(raw, list):
        return _err("body must be {slides: [...]}")
    slides = []
    for s in raw:
        if not isinstance(s, dict) or not isinstance(s.get("image_url"), str):
            return _err("each slide needs an image_url")
        slides.append({"image_url": s["image_url"], "caption": s.get("caption") or ""})
    try:
        job = pipeline.new_job(slides)
    except ValueError as e:
        return _err(str(e), status=400)
    storage.enqueue_step(job["id"], "init")
    return jsonify({"job_id": job["id"]}), 201


@app.get("/api/jobs/<job_id>")
def get_job(job_id):
    job = storage.kv_get(f"job:{job_id}")
    if not job:
        return _err("job not found", status=404)
    return jsonify(job)


@app.post("/api/jobs/<job_id>/step")
def job_step(job_id):
    """QStash worker entrypoint. A non-2xx response makes QStash retry."""
    from api import pipeline

    body = request.get_json(silent=True) or {}
    pipeline.run_step(job_id, body.get("step"), body.get("index"))
    return jsonify({"ok": True})


@app.post("/api/jobs/<job_id>/zcheck")
def job_zcheck(job_id):
    from api import pipeline

    body = request.get_json(silent=True) or {}
    decision = body.get("decision")
    if decision == "approve":
        ok, msg = pipeline.approve_job(job_id)
    elif decision == "abort":
        ok, msg = pipeline.abort_job(job_id)
    else:
        return _err("decision must be 'approve' or 'abort'", status=400)
    if not ok:
        return _err(msg, status=409)
    return jsonify({"ok": True})


# --------------------------------------------------------------------------- #
# Uploads (browser -> presigned PUT -> Blob)
# --------------------------------------------------------------------------- #
@app.post("/api/upload/presign")
def presign_upload():
    body = request.get_json(silent=True) or {}
    filename = body.get("filename") or "slide.png"
    content_type = body.get("content_type") or "image/png"
    if not content_type.startswith("image/"):
        return _err("content_type must be an image", status=400)
    pathname = f"uploads/{secrets_token()}_{_sanitize(filename)}"
    upload_url, public_url = storage.presign_upload(pathname, content_type)
    return jsonify({"upload_url": upload_url, "public_url": public_url})


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _err(message, status=500):
    resp = jsonify({"error": message})
    resp.status_code = status
    return resp


def secrets_token():
    import secrets

    return secrets.token_urlsafe(16)


def _sanitize(filename):
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(c for c in name if c.isalnum() or c in "._-").strip(".") or "image"

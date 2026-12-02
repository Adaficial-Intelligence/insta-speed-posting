"""KV + Blob + QStash helpers for the hosted app.

Heavy SDKs (upstash_redis, vercel_blob, requests) are imported lazily so the
OAuth/status routes stay cold-start cheap.
"""

import os


def base_url():
    """Stable public base URL of the deployed app (no trailing slash)."""
    return os.environ.get("APP_URL", "").rstrip("/")


# --------------------------------------------------------------------------- #
# Vercel KV (state) — every value is JSON-encoded
# --------------------------------------------------------------------------- #
_redis = None


def redis():
    global _redis
    if _redis is None:
        from upstash_redis import Redis

        _redis = Redis(url=os.environ["KV_REST_API_URL"], token=os.environ["KV_REST_API_TOKEN"])
    return _redis


def kv_get(key):
    import json

    raw = redis().get(key)
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return json.loads(raw)


def kv_set(key, value, ttl=60 * 60 * 24):
    import json

    redis().set(key, json.dumps(value), ex=ttl)


def kv_del(key):
    redis().delete(key)


# --------------------------------------------------------------------------- #
# Vercel Blob (files). Exported PNGs / result.zip are written server-side;
# the user's slide images go straight from the browser via a presigned PUT.
# --------------------------------------------------------------------------- #
def blob_put(pathname, data, content_type):
    from vercel_blob import put

    result = put(pathname, data, {"access": "public", "content_type": content_type})
    return result["url"]


def presign_upload(pathname, content_type):
    """Return (presigned PUT url, canonical public url) for a browser upload."""
    from vercel_blob import get_upload_url

    result = get_upload_url(pathname, {"access": "public", "content_type": content_type})
    upload_url = result["url"]
    return upload_url, upload_url.split("?", 1)[0]


# --------------------------------------------------------------------------- #
# Upstash QStash — durable step chaining (Vercel functions are stateless and
# capped at 60s; a self-POST can die at the cutoff, QStash retries for us).
# --------------------------------------------------------------------------- #
def enqueue_step(job_id, step, index=None):
    import requests

    body = {"step": step}
    if index is not None:
        body["index"] = index
    resp = requests.post(
        "https://qstash.upstash.io/v1/messages",
        headers={
            "Authorization": f"Bearer {os.environ['QSTASH_TOKEN']}",
            "Content-Type": "application/json",
        },
        json={"url": f"{base_url()}/api/jobs/{job_id}/step", "body": body, "retries": 3},
        timeout=15,
    )
    resp.raise_for_status()

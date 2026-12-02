"""DIY OAuth for the Canva MCP (PKCE + CIMD).

The SDK's OAuthClientProvider is an httpx2.Auth whose flow BLOCKS waiting for
the browser callback — impossible on serverless, where the callback is a
separate invocation. We reimplement only the thin URL-building + token
exchange (S256), hitting the same endpoints the SDK uses. Heavy MCP imports
live in canva_client.py, which is loaded lazily by step handlers.
"""

import base64
import hashlib
import secrets
from urllib.parse import urlencode

from api import storage

AUTH_BASE = "https://mcp.canva.com"
AUTHORIZE_URL = f"{AUTH_BASE}/authorize"
TOKEN_URL = f"{AUTH_BASE}/token"
MCP_SERVER_URL = "https://mcp.canva.com/mcp"
CLIENT_NAME = "Insta Speed Posting"
SCOPE = (
    "asset:read asset:write design:content:read design:content:write "
    "design:meta:read offline_access"
)


class NeedsReconnect(Exception):
    """Raised when the saved Canva token is missing or can no longer be refreshed."""


def client_metadata_doc(base):
    """The CIMD document served at /api/canva/client-metadata. client_id is
    this very URL (Canva's recommended public-client setup)."""
    client_id = f"{base}/api/canva/client-metadata"
    return {
        "client_id": client_id,
        "client_name": CLIENT_NAME,
        "redirect_uris": [f"{base}/api/canva/callback"],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "application_type": "web",
        "scope": SCOPE,
    }


def pkce_pair():
    """(verifier, challenge) for PKCE S256. 128 url-safe chars for the verifier."""
    verifier = secrets.token_urlsafe(96)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    return verifier, challenge


def build_authorize_url(base, state, challenge):
    params = {
        "client_id": f"{base}/api/canva/client-metadata",
        "redirect_uri": f"{base}/api/canva/callback",
        "response_type": "code",
        "scope": SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": MCP_SERVER_URL,
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def exchange_code(base, code, verifier):
    import requests

    resp = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": f"{base}/api/canva/callback",
            "client_id": f"{base}/api/canva/client-metadata",
            "code_verifier": verifier,
            "resource": MCP_SERVER_URL,
        },
        timeout=30,
    )
    resp.raise_for_status()
    token = resp.json()
    storage.kv_set("oauth:token", token)
    return token


def refresh_token(base, token):
    """Refresh and persist the token; return the new dict, or None on failure."""
    import requests

    try:
        resp = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": token.get("refresh_token", ""),
                "client_id": f"{base}/api/canva/client-metadata",
                "resource": MCP_SERVER_URL,
            },
            timeout=30,
        )
        if resp.status_code >= 400:
            return None
        new = resp.json()
        if not new.get("refresh_token"):
            new["refresh_token"] = token.get("refresh_token")
        storage.kv_set("oauth:token", new)
        return new
    except Exception:
        return None

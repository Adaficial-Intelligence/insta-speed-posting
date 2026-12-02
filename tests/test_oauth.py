import base64
import hashlib

from api import oauth

BASE = "https://example.vercel.app"


def test_metadata_client_id_is_metadata_url():
    doc = oauth.client_metadata_doc(BASE)
    assert doc["client_id"] == f"{BASE}/api/canva/client-metadata"


def test_metadata_redirect_uri():
    doc = oauth.client_metadata_doc(BASE)
    assert doc["redirect_uris"] == [f"{BASE}/api/canva/callback"]


def test_metadata_public_client_has_no_secret():
    doc = oauth.client_metadata_doc(BASE)
    assert doc["token_endpoint_auth_method"] == "none"
    assert "client_secret" not in doc


def test_metadata_grants_and_scope():
    doc = oauth.client_metadata_doc(BASE)
    assert doc["grant_types"] == ["authorization_code", "refresh_token"]
    assert doc["response_types"] == ["code"]
    assert "offline_access" in doc["scope"]


def test_pkce_pair_returns_verifier_and_challenge():
    verifier, challenge = oauth.pkce_pair()
    assert isinstance(verifier, str)
    assert isinstance(challenge, str)
    assert verifier
    assert challenge


def test_pkce_challenge_is_s256_of_verifier():
    verifier, challenge = oauth.pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .decode("ascii")
        .rstrip("=")
    )
    assert challenge == expected

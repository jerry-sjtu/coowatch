"""Code exchange only. No provider tokens are persisted or sent to the SPA."""

import secrets
from datetime import timedelta
from urllib.parse import urlencode

import jwt
import requests
from django.conf import settings
from django.utils.timezone import now

AUTHORIZE = {
    "google": "https://accounts.google.com/o/oauth2/v2/auth",
    "apple": "https://appleid.apple.com/auth/authorize",
    "github": "https://github.com/login/oauth/authorize",
}
TOKEN = {
    "google": "https://oauth2.googleapis.com/token",
    "apple": "https://appleid.apple.com/auth/token",
    "github": "https://github.com/login/oauth/access_token",
}
ISSUER = {"apple": "https://appleid.apple.com", "google": "https://accounts.google.com"}
KEYS = {
    "google": jwt.PyJWKClient("https://www.googleapis.com/oauth2/v3/certs", timeout=8),
    "apple": jwt.PyJWKClient("https://appleid.apple.com/auth/keys", timeout=8),
}


def available():
    return [p for p, config in settings.OAUTH.items() if all(config.values())]


def redirect_uri(request, p):
    return request.build_absolute_uri(f"/auth/{p}/callback")


def authorize_url(request, p, state, nonce):
    params = {
        "client_id": settings.OAUTH[p]["id"],
        "redirect_uri": redirect_uri(request, p),
        "response_type": "code",
        "state": state,
    }
    if p != "github":
        params["nonce"] = nonce
    if p == "apple":
        params["response_mode"] = "form_post"
    if p == "google":
        params["scope"] = "openid"
    return AUTHORIZE[p] + "?" + urlencode(params)


def exchange(request, p, code, nonce):
    config = settings.OAUTH[p]
    secret = config["secret"]
    if p == "apple":
        secret = jwt.encode(
            {
                "iss": config["team"],
                "iat": now(),
                "exp": now() + timedelta(minutes=5),
                "aud": ISSUER[p],
                "sub": config["id"],
            },
            secret,
            algorithm="ES256",
            headers={"kid": config["kid"]},
        )
    response = requests.post(
        TOKEN[p],
        data={
            "client_id": config["id"],
            "client_secret": secret,
            "redirect_uri": redirect_uri(request, p),
            "grant_type": "authorization_code",
            "code": code,
        },
        headers={"Accept": "application/json"},
        timeout=10,
        allow_redirects=False,
    )
    response.raise_for_status()
    tokens = response.json()
    if p == "github":
        profile = requests.get(
            "https://api.github.com/user",
            headers={
                "Authorization": "Bearer " + tokens["access_token"],
                "Accept": "application/vnd.github+json",
            },
            timeout=10,
            allow_redirects=False,
        )
        profile.raise_for_status()
        return str(int(profile.json()["id"]))
    token = tokens["id_token"]
    key = KEYS[p].get_signing_key_from_jwt(token).key
    claims = jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=config["id"],
        issuer=ISSUER[p],
        options={"require": ["exp", "iat", "nonce", "sub"]},
    )
    if not secrets.compare_digest(claims["nonce"], nonce) or not claims["sub"]:
        raise ValueError("Invalid identity")
    return claims["sub"]

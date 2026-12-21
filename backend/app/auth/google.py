"""Google OAuth 2.0 / OpenID Connect: authorization-code flow with PKCE.

We only need the user's identity, so the ID token is verified and then discarded;
no Google access or refresh tokens are stored.
"""

import asyncio
import base64
import hashlib
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - URL, not a secret
GOOGLE_JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
CLOCK_SKEW_SECONDS = 60


class InvalidIdTokenError(Exception):
    """The ID token failed signature or claim checks."""


class GoogleAuthError(Exception):
    """Google's token endpoint refused the exchange or returned something unusable."""


@dataclass(frozen=True)
class GoogleIdentity:
    sub: str
    email: str
    name: str
    picture: str | None


def new_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def verify_id_token(id_token: str, key: Any, *, client_id: str, nonce: str) -> GoogleIdentity:
    try:
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=client_id,
            leeway=CLOCK_SKEW_SECONDS,
            options={"require": ["iss", "aud", "sub", "exp", "iat"]},
        )
    except jwt.PyJWTError as error:
        raise InvalidIdTokenError(type(error).__name__) from error

    if claims["iss"] not in GOOGLE_ISSUERS:
        raise InvalidIdTokenError("issuer")
    token_nonce = claims.get("nonce")
    if not isinstance(token_nonce, str) or not secrets.compare_digest(token_nonce, nonce):
        raise InvalidIdTokenError("nonce")
    email = claims.get("email")
    if not isinstance(email, str) or not email or claims.get("email_verified") is not True:
        raise InvalidIdTokenError("email not verified")

    return GoogleIdentity(
        sub=str(claims["sub"]),
        email=email,
        name=str(claims.get("name") or email),
        picture=claims.get("picture"),
    )


class GoogleOAuthClient:
    def __init__(self, client_id: str, client_secret: str) -> None:
        self.client_id = client_id
        self._client_secret = client_secret
        self._jwks = jwt.PyJWKClient(GOOGLE_JWKS_URL, cache_keys=True, lifespan=3600)

    def authorize_url(
        self, *, redirect_uri: str, state: str, nonce: str, code_challenge: str
    ) -> str:
        query = urlencode(
            {
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "prompt": "select_account",
            }
        )
        return f"{GOOGLE_AUTHORIZE_URL}?{query}"

    async def exchange_code(self, *, code: str, code_verifier: str, redirect_uri: str) -> str:
        payload = await self._post_token(
            {
                "code": code,
                "client_id": self.client_id,
                "client_secret": self._client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            }
        )
        id_token = payload.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise GoogleAuthError("no id_token in token response")
        return id_token

    async def verify(self, id_token: str, nonce: str) -> GoogleIdentity:
        key = await self._signing_key(id_token)
        return verify_id_token(id_token, key, client_id=self.client_id, nonce=nonce)

    # Network calls, overridden in tests.

    async def _post_token(self, data: dict[str, str]) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=10) as http:
                response = await http.post(GOOGLE_TOKEN_URL, data=data)
        except httpx.HTTPError as error:
            raise GoogleAuthError(f"token endpoint unreachable: {type(error).__name__}") from error
        if response.status_code != 200:
            raise GoogleAuthError(f"token endpoint returned {response.status_code}")
        body = response.json()
        if not isinstance(body, dict):
            raise GoogleAuthError("token response is not an object")
        return body

    async def _signing_key(self, id_token: str) -> Any:
        try:
            signing_key = await asyncio.to_thread(self._jwks.get_signing_key_from_jwt, id_token)
        except jwt.PyJWTError as error:
            raise InvalidIdTokenError(f"signing key: {type(error).__name__}") from error
        return signing_key.key

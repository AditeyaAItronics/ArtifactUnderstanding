"""Signed cookies: the user session and the short-lived login (OAuth state) cookie.

Sessions are stateless: a signed, timestamped payload with the user id. Signing uses
itsdangerous with separate salts, so a login cookie can never be replayed as a session.
"""

import time
import uuid
from dataclasses import dataclass
from typing import Any

from itsdangerous import BadData, URLSafeTimedSerializer

LOGIN_MAX_AGE_SECONDS = 600
SESSION_REFRESH_AFTER_SECONDS = 86400


@dataclass(frozen=True)
class SessionData:
    user_id: uuid.UUID
    issued_at: int


@dataclass(frozen=True)
class LoginState:
    state: str
    code_verifier: str
    nonce: str


def cookie_name(base: str, *, secure: bool) -> str:
    # The __Host- prefix makes browsers reject the cookie unless it is Secure, Path=/,
    # and has no Domain, so a subdomain can't plant or override it.
    return f"__Host-{base}" if secure else base


class SessionCodec:
    def __init__(self, secret: str, session_max_age_seconds: int) -> None:
        self.session_max_age_seconds = session_max_age_seconds
        self._session = URLSafeTimedSerializer(secret, salt="session")
        self._login = URLSafeTimedSerializer(secret, salt="oauth-login")

    def dump_session(self, user_id: uuid.UUID) -> str:
        return self._session.dumps({"uid": str(user_id), "iat": int(time.time())})

    def load_session(self, token: str) -> SessionData | None:
        payload = self._load(self._session, token, self.session_max_age_seconds)
        if payload is None:
            return None
        try:
            return SessionData(user_id=uuid.UUID(payload["uid"]), issued_at=int(payload["iat"]))
        except (KeyError, TypeError, ValueError):
            return None

    def dump_login(self, login: LoginState) -> str:
        return self._login.dumps(
            {"state": login.state, "verifier": login.code_verifier, "nonce": login.nonce}
        )

    def load_login(self, token: str) -> LoginState | None:
        payload = self._load(self._login, token, LOGIN_MAX_AGE_SECONDS)
        if payload is None:
            return None
        try:
            return LoginState(
                state=str(payload["state"]),
                code_verifier=str(payload["verifier"]),
                nonce=str(payload["nonce"]),
            )
        except (KeyError, TypeError):
            return None

    @staticmethod
    def _load(
        serializer: URLSafeTimedSerializer, token: str, max_age: int
    ) -> dict[str, Any] | None:
        if not token:
            return None
        try:
            payload = serializer.loads(token, max_age=max_age)
        except BadData:
            return None
        return payload if isinstance(payload, dict) else None

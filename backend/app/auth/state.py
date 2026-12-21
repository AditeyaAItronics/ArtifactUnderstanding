from dataclasses import dataclass

from fastapi import HTTPException, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.google import GoogleOAuthClient
from app.auth.session import SessionCodec, cookie_name
from app.config import Settings


@dataclass(frozen=True)
class Cookies:
    """Cookie names and attributes. Known even when sign-in is disabled, so logout works."""

    session: str
    login: str
    secure: bool

    @classmethod
    def from_settings(cls, settings: Settings) -> "Cookies":
        secure = settings.secure_cookies
        return cls(
            session=cookie_name("session", secure=secure),
            login=cookie_name("oauth_login", secure=secure),
            secure=secure,
        )

    def set(self, response: Response, name: str, value: str, max_age: int) -> None:
        response.set_cookie(
            name,
            value,
            max_age=max_age,
            path="/",
            secure=self.secure,
            httponly=True,
            samesite="lax",
        )

    def delete(self, response: Response, name: str) -> None:
        response.delete_cookie(name, path="/", secure=self.secure, httponly=True, samesite="lax")


@dataclass(frozen=True)
class AuthState:
    settings: Settings
    codec: SessionCodec
    google: GoogleOAuthClient
    sessionmaker: async_sessionmaker[AsyncSession]
    cookies: Cookies


def get_auth(request: Request) -> AuthState:
    auth: AuthState | None = request.app.state.auth
    if auth is None:
        raise HTTPException(status_code=503, detail="Google sign-in is not configured")
    return auth

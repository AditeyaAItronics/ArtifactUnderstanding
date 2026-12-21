import logging
import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse

from app.auth.deps import CurrentUserDep
from app.auth.google import GoogleAuthError, InvalidIdTokenError, new_pkce_pair
from app.auth.session import LOGIN_MAX_AGE_SECONDS, LoginState
from app.auth.state import AuthState, Cookies, get_auth
from app.auth.users import upsert_google_user

logger = logging.getLogger(__name__)
router = APIRouter()

AuthDep = Annotated[AuthState, Depends(get_auth)]


@router.get("/auth/google/login")
async def login(auth: AuthDep) -> RedirectResponse:
    code_verifier, code_challenge = new_pkce_pair()
    login_state = LoginState(
        state=secrets.token_urlsafe(32),
        code_verifier=code_verifier,
        nonce=secrets.token_urlsafe(32),
    )
    url = auth.google.authorize_url(
        redirect_uri=auth.settings.google_redirect_uri,
        state=login_state.state,
        nonce=login_state.nonce,
        code_challenge=code_challenge,
    )
    response = RedirectResponse(url, status_code=302)
    auth.cookies.set(
        response, auth.cookies.login, auth.codec.dump_login(login_state), LOGIN_MAX_AGE_SECONDS
    )
    return response


@router.get("/auth/google/callback")
async def callback(
    request: Request,
    auth: AuthDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    login_state = auth.codec.load_login(request.cookies.get(auth.cookies.login, ""))

    def finish(location: str) -> RedirectResponse:
        # The login cookie is single-use: always cleared, whatever the outcome.
        response = RedirectResponse(location, status_code=302)
        auth.cookies.delete(response, auth.cookies.login)
        return response

    if error:
        return finish("/login?error=cancelled")
    if (
        login_state is None
        or not code
        or not state
        or not secrets.compare_digest(state, login_state.state)
    ):
        logger.warning("Google callback rejected: missing or mismatched state")
        return finish("/login?error=failed")

    try:
        id_token = await auth.google.exchange_code(
            code=code,
            code_verifier=login_state.code_verifier,
            redirect_uri=auth.settings.google_redirect_uri,
        )
        identity = await auth.google.verify(id_token, login_state.nonce)
    except (GoogleAuthError, InvalidIdTokenError) as failure:
        logger.warning("Google sign-in failed: %s", failure)
        return finish("/login?error=failed")

    user_id = await upsert_google_user(auth.sessionmaker, identity)
    response = finish("/")
    auth.cookies.set(
        response,
        auth.cookies.session,
        auth.codec.dump_session(user_id),
        auth.codec.session_max_age_seconds,
    )
    logger.info("User %s signed in", user_id)
    return response


@router.post("/auth/logout", status_code=204)
async def logout(request: Request) -> Response:
    cookies = Cookies.from_settings(request.app.state.settings)
    response = Response(status_code=204)
    cookies.delete(response, cookies.session)
    return response


@router.get("/me")
async def me(user: CurrentUserDep) -> dict[str, str | None]:
    return {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "avatar_url": user.avatar_url,
    }

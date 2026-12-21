import time
import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response

from app.auth.session import SESSION_REFRESH_AFTER_SECONDS
from app.auth.state import AuthState
from app.auth.users import get_user

NOT_SIGNED_IN = HTTPException(status_code=401, detail="Not signed in")


@dataclass(frozen=True)
class CurrentUser:
    id: uuid.UUID
    email: str
    name: str
    avatar_url: str | None


async def current_user(request: Request, response: Response) -> CurrentUser:
    """The signed-in user, or 401. Refreshes the session cookie once it is a day old."""
    auth: AuthState | None = request.app.state.auth
    if auth is None:
        raise NOT_SIGNED_IN
    session = auth.codec.load_session(request.cookies.get(auth.cookies.session, ""))
    if session is None:
        raise NOT_SIGNED_IN
    user = await get_user(auth.sessionmaker, session.user_id)
    if user is None:
        raise NOT_SIGNED_IN

    if time.time() - session.issued_at > SESSION_REFRESH_AFTER_SECONDS:
        auth.cookies.set(
            response,
            auth.cookies.session,
            auth.codec.dump_session(user.id),
            auth.codec.session_max_age_seconds,
        )
    return CurrentUser(id=user.id, email=user.email, name=user.name, avatar_url=user.avatar_url)


CurrentUserDep = Annotated[CurrentUser, Depends(current_user)]

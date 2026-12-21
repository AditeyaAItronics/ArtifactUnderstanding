"""User records. The users table is outside tenant RLS, so it is only touched here,
through system sessions, during sign-in and session checks."""

import uuid

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.google import GoogleIdentity
from app.db.models import User
from app.db.tenant import system_session


async def upsert_google_user(
    sessionmaker: async_sessionmaker[AsyncSession], identity: GoogleIdentity
) -> uuid.UUID:
    statement = (
        insert(User)
        .values(
            google_sub=identity.sub,
            email=identity.email,
            name=identity.name,
            avatar_url=identity.picture,
        )
        .on_conflict_do_update(
            index_elements=[User.google_sub],
            set_={
                "email": identity.email,
                "name": identity.name,
                "avatar_url": identity.picture,
                "last_login_at": func.now(),
            },
        )
        .returning(User.id)
    )
    async with system_session(sessionmaker) as session:
        return (await session.execute(statement)).scalar_one()


async def get_user(
    sessionmaker: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> User | None:
    async with system_session(sessionmaker) as session:
        return await session.get(User, user_id)

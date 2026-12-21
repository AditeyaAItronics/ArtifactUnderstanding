"""Database sessions scoped to one tenant.

Request handlers must use `tenant_session`. It switches the transaction to the restricted
`app_tenant` role and sets `app.user_id`, so Row-Level Security limits every query to that
user's rows even if a query forgets its own `user_id` filter. Both settings are
transaction-local (`SET LOCAL` / `set_config(..., true)`), so a pooled connection never
carries one user's context into the next transaction.

`system_session` runs as the connection's own (owner) role, which RLS does not restrict.
Use it only for the users table during sign-in and for the startup recovery job.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

TENANT_ROLE = "app_tenant"


@asynccontextmanager
async def tenant_session(
    sessionmaker: async_sessionmaker[AsyncSession], user_id: uuid.UUID
) -> AsyncIterator[AsyncSession]:
    if not isinstance(user_id, uuid.UUID):
        raise TypeError("user_id must be a uuid.UUID")
    async with sessionmaker() as session, session.begin():
        await session.execute(text(f"SET LOCAL ROLE {TENANT_ROLE}"))
        await session.execute(
            text("SELECT set_config('app.user_id', :user_id, true)"), {"user_id": str(user_id)}
        )
        yield session


@asynccontextmanager
async def system_session(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with sessionmaker() as session, session.begin():
        yield session

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import Settings, async_database_url


def create_engine(settings: Settings) -> AsyncEngine | None:
    """Create the async engine. Lazy: no connection is opened until first use."""
    if not settings.database_url:
        return None
    return create_async_engine(
        async_database_url(settings.database_url),
        pool_pre_ping=True,
        # Errors must not echo the values being written: those are document and chat text.
        hide_parameters=True,
        connect_args={"timeout": settings.db_connect_timeout_seconds},
    )


async def database_reachable(engine: AsyncEngine) -> bool:
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception:
        return False
    return True

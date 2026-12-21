from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import health
from app.config import Settings, get_settings
from app.db import create_engine
from app.spa import create_spa_router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    engine = create_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        if engine is not None:
            await engine.dispose()

    app = FastAPI(
        title="ArtifactUnderstanding",
        lifespan=lifespan,
        docs_url="/api/docs" if settings.app_env != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
    )
    app.state.settings = settings
    app.state.engine = engine
    # Request handlers open sessions via app.db.tenant.tenant_session(app.state.sessionmaker, ...)
    app.state.sessionmaker = (
        async_sessionmaker(engine, expire_on_commit=False) if engine is not None else None
    )

    app.include_router(health.router, prefix="/api")
    # Must be last: catch-all for the single-page app.
    app.include_router(create_spa_router(settings.static_dir))
    return app


app = create_app()

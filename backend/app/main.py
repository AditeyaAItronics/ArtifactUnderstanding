import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import health
from app.auth import routes as auth_routes
from app.auth.google import GoogleOAuthClient
from app.auth.session import SessionCodec
from app.auth.state import AuthState, Cookies
from app.config import Settings, get_settings
from app.db import create_engine
from app.documents import routes as document_routes
from app.security import require_csrf_header
from app.spa import create_spa_router

logger = logging.getLogger(__name__)


def build_auth(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession] | None,
    google: GoogleOAuthClient | None,
) -> AuthState | None:
    if not settings.auth_configured or sessionmaker is None:
        logger.warning(
            "Google sign-in disabled: set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, "
            "SESSION_SECRET (32+ characters) and DATABASE_URL"
        )
        return None
    assert settings.google_client_id and settings.google_client_secret and settings.session_secret
    return AuthState(
        settings=settings,
        codec=SessionCodec(
            settings.session_secret.get_secret_value(),
            session_max_age_seconds=settings.session_max_age_days * 86400,
        ),
        google=google
        or GoogleOAuthClient(
            settings.google_client_id, settings.google_client_secret.get_secret_value()
        ),
        sessionmaker=sessionmaker,
        cookies=Cookies.from_settings(settings),
    )


def create_app(
    settings: Settings | None = None, google: GoogleOAuthClient | None = None
) -> FastAPI:
    settings = settings or get_settings()
    engine = create_engine(settings)
    # Request handlers open sessions via app.db.tenant.tenant_session(app.state.sessionmaker, ...)
    sessionmaker = (
        async_sessionmaker(engine, expire_on_commit=False) if engine is not None else None
    )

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
    app.state.sessionmaker = sessionmaker
    app.state.auth = build_auth(settings, sessionmaker, google)

    app.middleware("http")(require_csrf_header)
    app.include_router(health.router, prefix="/api")
    app.include_router(auth_routes.router, prefix="/api")
    app.include_router(document_routes.router, prefix="/api")
    # Must be last: catch-all for the single-page app.
    app.include_router(create_spa_router(settings.static_dir))
    return app


app = create_app()

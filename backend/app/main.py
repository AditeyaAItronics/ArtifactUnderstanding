import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import health
from app.analysis.llm import AdkGenerator, ChatModel, TextGenerator
from app.analysis.worker import AnalysisWorker
from app.auth import routes as auth_routes
from app.auth.google import GoogleOAuthClient
from app.auth.session import SessionCodec
from app.auth.state import AuthState, Cookies
from app.chat import routes as chat_routes
from app.chat.service import ChatService
from app.config import Settings, get_settings
from app.db import create_engine
from app.documents import routes as document_routes
from app.logging_config import configure_logging
from app.ratelimit import build_limits
from app.security import harden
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


def build_ai(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession] | None,
    generator: TextGenerator | None,
    chat_model: ChatModel | None,
) -> tuple[AnalysisWorker | None, ChatService | None]:
    """Analysis worker and chat service. Both share one Groq client unless tests inject fakes."""
    if sessionmaker is None:
        return None, None
    if generator is None or chat_model is None:
        if settings.groq_api_key is not None and settings.groq_api_key.get_secret_value():
            shared = AdkGenerator(
                settings.groq_model, api_key=settings.groq_api_key.get_secret_value()
            )
            generator = generator or shared
            chat_model = chat_model or shared
        else:
            logger.warning("AI analysis and chat disabled: set GROQ_API_KEY")
    analysis = (
        AnalysisWorker(
            sessionmaker,
            generator,
            concurrency=settings.analysis_concurrency,
            text_budget=settings.analysis_text_budget_chars,
            max_attempts=settings.analysis_max_attempts,
        )
        if generator is not None
        else None
    )
    chat = (
        ChatService(
            sessionmaker,
            chat_model,
            text_budget=settings.analysis_text_budget_chars,
            history_limit=settings.chat_history_messages,
        )
        if chat_model is not None
        else None
    )
    return analysis, chat


def create_app(
    settings: Settings | None = None,
    google: GoogleOAuthClient | None = None,
    generator: TextGenerator | None = None,
    chat_model: ChatModel | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    engine = create_engine(settings)
    # Request handlers open sessions via app.db.tenant.tenant_session(app.state.sessionmaker, ...)
    sessionmaker = (
        async_sessionmaker(engine, expire_on_commit=False) if engine is not None else None
    )

    analysis, chat = build_ai(settings, sessionmaker, generator, chat_model)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings.app_env != "test":
            configure_logging()
        if analysis is not None:
            await analysis.start()
            try:
                await analysis.recover()
            except Exception:
                # A database hiccup at boot must not stop the app; recovery runs next start.
                logger.exception("Could not queue unfinished documents for analysis")
        try:
            yield
        finally:
            if analysis is not None:
                await analysis.stop()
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
    app.state.analysis = analysis
    app.state.chat = chat
    app.state.limits = build_limits(settings)

    harden(app, settings)
    app.include_router(health.router, prefix="/api")
    app.include_router(auth_routes.router, prefix="/api")
    app.include_router(document_routes.router, prefix="/api")
    app.include_router(document_routes.facets_router, prefix="/api")
    app.include_router(chat_routes.router, prefix="/api")
    # Must be last: catch-all for the single-page app.
    app.include_router(create_spa_router(settings.static_dir))
    return app


app = create_app()

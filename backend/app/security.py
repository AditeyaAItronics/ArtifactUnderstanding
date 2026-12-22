"""Request hardening: CSRF check, security headers, request ids, generic 500s, access log."""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from app.config import Settings

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "x-requested-with"
CSRF_VALUE = "fetch"

access_log = logging.getLogger("app.access")
logger = logging.getLogger(__name__)

# The built app has no inline scripts or styles, so nothing needs 'unsafe-inline'. Images may
# come from Google, for profile pictures.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self'",
        "img-src 'self' data: https://*.googleusercontent.com",
        "connect-src 'self'",
        "font-src 'self'",
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
)
HSTS = "max-age=31536000"


def security_headers(settings: Settings) -> dict[str, str]:
    headers = {
        "Content-Security-Policy": CONTENT_SECURITY_POLICY,
        "X-Content-Type-Options": "nosniff",
        # Document ids appear in page addresses; never send them to another site.
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Cross-Origin-Opener-Policy": "same-origin",
    }
    if settings.secure_cookies:
        headers["Strict-Transport-Security"] = HSTS
    return headers


async def require_csrf_header(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """CSRF defence for state-changing API calls.

    Browsers can't add a custom header to a cross-site request without a CORS preflight,
    and this app never allows CORS, so only our own frontend can send it. Combined with
    SameSite=Lax session cookies.
    """
    if (
        request.method not in SAFE_METHODS
        and request.url.path.startswith("/api/")
        and request.headers.get(CSRF_HEADER) != CSRF_VALUE
    ):
        return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)
    return await call_next(request)


def harden(app: FastAPI, settings: Settings) -> None:
    """Install the CSRF check and, outside it, headers, request ids, error and access logs."""
    headers = security_headers(settings)
    app.middleware("http")(require_csrf_header)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Always our own id: a caller-supplied one could be used to forge log lines.
        request_id = uuid.uuid4().hex
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "Unhandled error on %s %s [%s]", request.method, request.url.path, request_id
            )
            response = JSONResponse(
                {"detail": f"Something went wrong. Reference: {request_id}"}, status_code=500
            )
        for name, value in headers.items():
            response.headers[name] = value
        response.headers["X-Request-ID"] = request_id
        if request.url.path.startswith("/api") and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        # Path only: query strings can hold search terms and one-time sign-in codes.
        access_log.info(
            "%s %s %d %.0fms [%s]",
            request.method,
            request.url.path,
            response.status_code,
            (time.perf_counter() - started) * 1000,
            request_id,
        )
        return response

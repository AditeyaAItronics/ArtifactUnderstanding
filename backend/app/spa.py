"""Serve the built React app: real files when they exist, index.html for client-side routes."""

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, Response

IMMUTABLE = "public, max-age=31536000, immutable"
NO_CACHE = "no-cache"

MISSING_BUILD_PAGE = (
    "<!doctype html><title>Frontend not built</title>"
    "<p>The frontend has not been built. Run <code>npm run build</code> in "
    "<code>frontend/</code>, or use the Vite dev server.</p>"
)


def create_spa_router(static_dir: Path) -> APIRouter:
    router = APIRouter()
    root = static_dir.resolve()

    @router.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def spa(full_path: str) -> Response:
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")

        candidate = (root / full_path).resolve()
        if full_path and candidate.is_relative_to(root) and candidate.is_file():
            cache = IMMUTABLE if candidate.parent == root / "assets" else NO_CACHE
            return FileResponse(candidate, headers={"Cache-Control": cache})

        if full_path.startswith("assets/"):
            raise HTTPException(status_code=404, detail="Not found")

        index = root / "index.html"
        if not index.is_file():
            return HTMLResponse(MISSING_BUILD_PAGE, status_code=503)
        return FileResponse(index, headers={"Cache-Control": NO_CACHE})

    return router

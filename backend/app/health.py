from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.db import database_reachable

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    engine = request.app.state.engine
    if engine is None:
        return JSONResponse({"status": "ok", "database": "not_configured"})
    if await database_reachable(engine):
        return JSONResponse({"status": "ok", "database": "ok"})
    return JSONResponse({"status": "degraded", "database": "unavailable"}, status_code=503)

import asyncio
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analysis.worker import AnalysisWorker
from app.auth.deps import CurrentUserDep
from app.config import Settings
from app.db.tenant import tenant_session
from app.documents import repository, search
from app.documents.chunking import chunk_text
from app.documents.extraction import MIME_TYPES, RejectedFileError, clean_filename, extract
from app.documents.schemas import (
    DocumentDetail,
    DocumentOut,
    DocumentPage,
    DocumentText,
    Facets,
    FacetValue,
)
from app.ratelimit import rate_limited

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents")
facets_router = APIRouter()

EXTRACTION_TIMEOUT_SECONDS = 60
NOT_FOUND = HTTPException(status_code=404, detail="Document not found")


def database(request: Request) -> async_sessionmaker[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] | None = request.app.state.sessionmaker
    if sessionmaker is None:
        raise HTTPException(status_code=503, detail="Database is not configured")
    return sessionmaker


@router.post("", status_code=201, dependencies=[Depends(rate_limited("upload"))])
async def upload_document(request: Request, user: CurrentUserDep, file: UploadFile) -> DocumentOut:
    settings: Settings = request.app.state.settings
    sessionmaker = database(request)

    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(
            status_code=413, detail=f"Files can be up to {settings.max_upload_mb} MB."
        )

    filename = clean_filename(file.filename or "")
    try:
        extracted = await asyncio.wait_for(
            asyncio.to_thread(extract, filename, data, max_chars=settings.max_document_chars),
            timeout=EXTRACTION_TIMEOUT_SECONDS,
        )
    except RejectedFileError as rejected:
        raise HTTPException(status_code=rejected.status_code, detail=rejected.message) from None
    except TimeoutError:
        logger.warning("Extraction timed out for user %s", user.id)
        raise HTTPException(
            status_code=400, detail="This file took too long to read. Try a smaller file."
        ) from None
    chunks = [] if extracted.failure else chunk_text(extracted.text)

    async with tenant_session(sessionmaker, user.id) as session:
        if await repository.count_documents(session, user.id) >= settings.max_documents_per_user:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"You've reached the limit of {settings.max_documents_per_user} documents. "
                    "Delete some to upload more."
                ),
            )
        document = await repository.create_document(
            session,
            user_id=user.id,
            filename=filename,
            mime_type=MIME_TYPES[extracted.kind],
            size_bytes=len(data),
            text=extracted.text,
            failure=extracted.failure,
            chunks=chunks,
        )
        result = DocumentOut.build(document)
    logger.info("User %s uploaded document %s (%s)", user.id, result.id, result.status)
    # After commit, so the worker's own transaction can see the document.
    analysis: AnalysisWorker | None = request.app.state.analysis
    if analysis is not None and result.status == "pending":
        analysis.enqueue(user.id, result.id)
    return result


@router.get("")
async def list_documents(
    request: Request,
    user: CurrentUserDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    tag: Annotated[str | None, Query(max_length=40)] = None,
    doc_type: Annotated[str | None, Query(max_length=40)] = None,
    status: search.Status | None = None,
    sort: search.Sort | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
) -> DocumentPage:
    """Newest first; with `q`, best match first (unless sort=newest), with snippets."""
    filters = search.Filters(q=q, tag=tag, doc_type=doc_type, status=status, sort=sort)
    async with tenant_session(database(request), user.id) as session:
        hits, total = await search.search_documents(
            session, user.id, filters, page=page, page_size=page_size
        )
        items = [
            DocumentOut.build(
                h.document, h.tags, h.doc_type, h.snippet, h.chat_message_count, h.last_chat_at
            )
            for h in hits
        ]
    return DocumentPage(items=items, total=total, page=page, page_size=page_size)


@facets_router.get("/facets")
async def get_facets(request: Request, user: CurrentUserDep) -> Facets:
    """The user's tags and document types with counts, for the library filters."""
    async with tenant_session(database(request), user.id) as session:
        tags, doc_types = await search.facets(session, user.id)
    return Facets(
        tags=[FacetValue(value=v, count=c) for v, c in tags],
        doc_types=[FacetValue(value=v, count=c) for v, c in doc_types],
    )


@router.get("/{document_id}")
async def get_document(
    request: Request, user: CurrentUserDep, document_id: uuid.UUID
) -> DocumentDetail:
    async with tenant_session(database(request), user.id) as session:
        found = await repository.get_document_with_analysis(session, user.id, document_id)
        if found is None:
            raise NOT_FOUND
        return DocumentDetail.from_models(*found)


@router.post(
    "/{document_id}/reanalyze",
    status_code=202,
    dependencies=[Depends(rate_limited("reanalyze"))],
)
async def reanalyze_document(
    request: Request, user: CurrentUserDep, document_id: uuid.UUID
) -> DocumentDetail:
    sessionmaker = database(request)
    analysis: AnalysisWorker | None = request.app.state.analysis
    async with tenant_session(sessionmaker, user.id) as session:
        if await repository.get_document_with_analysis(session, user.id, document_id) is None:
            raise NOT_FOUND
        if analysis is None:
            raise HTTPException(status_code=503, detail="AI analysis isn't configured.")
        outcome = await repository.reset_for_analysis(session, user.id, document_id)
        if outcome == "busy":
            raise HTTPException(status_code=409, detail="This document is already being analyzed.")
        if outcome == "no_text":
            raise HTTPException(status_code=409, detail="This document has no text to analyze.")
        if outcome == "not_found":
            raise NOT_FOUND
        found = await repository.get_document_with_analysis(session, user.id, document_id)
        assert found is not None
        result = DocumentDetail.from_models(*found)
    analysis.enqueue(user.id, document_id)
    logger.info("User %s asked to re-analyze document %s", user.id, document_id)
    return result


@router.get("/{document_id}/text")
async def get_document_text(
    request: Request, user: CurrentUserDep, document_id: uuid.UUID
) -> DocumentText:
    async with tenant_session(database(request), user.id) as session:
        document = await repository.get_document(session, user.id, document_id)
        if document is None:
            raise NOT_FOUND
        return DocumentText(id=document.id, text=document.text)


@router.delete("/{document_id}", status_code=204)
async def delete_document(
    request: Request, user: CurrentUserDep, document_id: uuid.UUID
) -> Response:
    async with tenant_session(database(request), user.id) as session:
        if not await repository.delete_document(session, user.id, document_id):
            raise NOT_FOUND
    logger.info("User %s deleted document %s", user.id, document_id)
    return Response(status_code=204)

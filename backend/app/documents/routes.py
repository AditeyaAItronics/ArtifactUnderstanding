import asyncio
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.deps import CurrentUserDep
from app.config import Settings
from app.db.tenant import tenant_session
from app.documents import repository
from app.documents.chunking import chunk_text
from app.documents.extraction import MIME_TYPES, RejectedFileError, clean_filename, extract
from app.documents.schemas import DocumentOut, DocumentPage, DocumentText

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents")

EXTRACTION_TIMEOUT_SECONDS = 60
NOT_FOUND = HTTPException(status_code=404, detail="Document not found")


def database(request: Request) -> async_sessionmaker[AsyncSession]:
    sessionmaker: async_sessionmaker[AsyncSession] | None = request.app.state.sessionmaker
    if sessionmaker is None:
        raise HTTPException(status_code=503, detail="Database is not configured")
    return sessionmaker


@router.post("", status_code=201)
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
        result = DocumentOut.model_validate(document)
    logger.info("User %s uploaded document %s (%s)", user.id, result.id, result.status)
    return result


@router.get("")
async def list_documents(
    request: Request,
    user: CurrentUserDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
) -> DocumentPage:
    async with tenant_session(database(request), user.id) as session:
        documents, total = await repository.list_documents(
            session, user.id, page=page, page_size=page_size
        )
        items = [DocumentOut.model_validate(d) for d in documents]
    return DocumentPage(items=items, total=total, page=page, page_size=page_size)


@router.get("/{document_id}")
async def get_document(
    request: Request, user: CurrentUserDep, document_id: uuid.UUID
) -> DocumentOut:
    async with tenant_session(database(request), user.id) as session:
        document = await repository.get_document(session, user.id, document_id)
        if document is None:
            raise NOT_FOUND
        return DocumentOut.model_validate(document)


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

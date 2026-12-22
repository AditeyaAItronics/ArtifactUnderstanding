import uuid
from datetime import datetime

from pydantic import BaseModel

from app.db.models import Analysis, Document


class AnalysisOut(BaseModel):
    summary: str
    key_points: list[str]
    tags: list[str]
    doc_type: str
    model: str
    created_at: datetime


class SnippetPart(BaseModel):
    text: str
    match: bool


class DocumentOut(BaseModel):
    id: uuid.UUID
    filename: str
    mime_type: str
    size_bytes: int
    char_count: int
    status: str
    error: str | None
    created_at: datetime
    # From the analysis, once there is one.
    tags: list[str]
    doc_type: str | None
    # Search results only: the best-matching passage, as plain text parts.
    snippet: list[SnippetPart] | None = None
    chat_message_count: int = 0
    last_chat_at: datetime | None = None

    @classmethod
    def build(
        cls,
        document: Document,
        tags: list[str] | None = None,
        doc_type: str | None = None,
        snippet: list[tuple[str, bool]] | None = None,
        chat_message_count: int = 0,
        last_chat_at: datetime | None = None,
    ) -> "DocumentOut":
        return cls(
            id=document.id,
            filename=document.filename,
            mime_type=document.mime_type,
            size_bytes=document.size_bytes,
            char_count=document.char_count,
            status=document.status,
            error=document.error,
            created_at=document.created_at,
            tags=tags or [],
            doc_type=doc_type,
            snippet=[SnippetPart(text=t, match=m) for t, m in snippet] if snippet else None,
            chat_message_count=chat_message_count,
            last_chat_at=last_chat_at,
        )


class DocumentDetail(DocumentOut):
    analysis: AnalysisOut | None

    @classmethod
    def from_models(cls, document: Document, analysis: Analysis | None) -> "DocumentDetail":
        base = DocumentOut.build(
            document,
            analysis.tags if analysis else None,
            analysis.doc_type if analysis else None,
        )
        return cls(
            **base.model_dump(),
            analysis=AnalysisOut(
                summary=analysis.summary,
                key_points=analysis.key_points,
                tags=analysis.tags,
                doc_type=analysis.doc_type,
                model=analysis.model,
                created_at=analysis.created_at,
            )
            if analysis
            else None,
        )


class DocumentPage(BaseModel):
    items: list[DocumentOut]
    total: int
    page: int
    page_size: int


class FacetValue(BaseModel):
    value: str
    count: int


class Facets(BaseModel):
    tags: list[FacetValue]
    doc_types: list[FacetValue]


class DocumentText(BaseModel):
    id: uuid.UUID
    text: str

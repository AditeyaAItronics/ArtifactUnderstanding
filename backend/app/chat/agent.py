"""What the chat model is told, and the one tool it may use.

The search tool is built per request, bound on the server to one user and one document.
It takes only a query from the model, so neither the model nor text inside a document can
point it at another document or another user. It reads through a tenant session (RLS).
"""

import uuid

from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analysis.analyzer import UNTRUSTED, wrap_untrusted
from app.analysis.llm import Tool
from app.db.models import DocumentChunk
from app.db.tenant import tenant_session

PASSAGE_LIMIT = 5
# Chunks are ~2,000 characters plus ~200 of overlap; this only guards against outliers.
MAX_PASSAGE_CHARS = 3000
MAX_QUERY_CHARS = 200
NO_MATCHES = "No passages matched. Try other words."
EMPTY_QUERY = "Give some words to search for."

BASE_INSTRUCTION = f"""You answer questions about one document for its owner. {UNTRUSTED}

Answer only from the document. Support answers with short quotes from it in quotation
marks. If the document does not contain the answer, say so plainly; do not guess and do not
use outside knowledge. Be concise. Use plain text; short lists are fine."""

LONG_DOCUMENT_NOTE = """The document is too long to show in full. Before answering, use the
search_in_document tool to find relevant passages; search again with different words if the
first results don't answer the question. Answer only from passages you found."""


def build_instruction(text: str | None, summary: str | None) -> str:
    """`text` is the whole document when it fits; otherwise None and the tool is used."""
    if text is not None:
        return BASE_INSTRUCTION + "\n\n" + wrap_untrusted("document", text)
    parts = [BASE_INSTRUCTION, LONG_DOCUMENT_NOTE]
    if summary:
        parts.append(
            "For orientation, a summary of the document:\n" + wrap_untrusted("summary", summary)
        )
    return "\n\n".join(parts)


def make_search_tool(
    sessionmaker: async_sessionmaker[AsyncSession], user_id: uuid.UUID, document_id: uuid.UUID
) -> Tool:
    async def search_in_document(query: str) -> str:
        """Search the document for passages about a topic.

        Args:
            query: A few keywords describing what to look for.

        Returns:
            The best-matching passages, most relevant first, each labeled with its position.
        """
        query = query.strip()[:MAX_QUERY_CHARS]
        if not query:
            return EMPTY_QUERY
        # Any of the query's words may match (OR), ranked by how well each passage covers
        # them: models tend to pass several keywords, and requiring all would miss passages.
        any_word = func.to_tsquery(
            literal_column("'simple'::regconfig"),
            func.array_to_string(
                func.tsvector_to_array(
                    func.to_tsvector(literal_column("'english'::regconfig"), query)
                ),
                " | ",
            ),
        )
        rank = func.ts_rank_cd(DocumentChunk.search_vector, any_word)
        async with tenant_session(sessionmaker, user_id) as session:
            rows = (
                await session.execute(
                    select(DocumentChunk.ordinal, DocumentChunk.content)
                    .where(
                        DocumentChunk.document_id == document_id,
                        DocumentChunk.user_id == user_id,
                        DocumentChunk.search_vector.op("@@")(any_word),
                    )
                    .order_by(rank.desc(), DocumentChunk.ordinal)
                    .limit(PASSAGE_LIMIT)
                )
            ).all()
        if not rows:
            return NO_MATCHES
        return "\n\n".join(
            f"[Passage {ordinal + 1}]\n{content[:MAX_PASSAGE_CHARS]}" for ordinal, content in rows
        )

    return search_in_document

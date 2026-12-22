import { useCallback, useEffect, useRef, useState, type DragEvent } from 'react'
import { Link, useSearchParams } from 'react-router'
import {
  ACCEPTED_EXTENSIONS,
  ApiError,
  MAX_UPLOAD_MB,
  checkFile,
  getFacets,
  getRecentChats,
  listDocuments,
  uploadDocument,
  type DocumentSummary,
  type Facets,
  type FacetValue,
  type RecentChat,
  type SnippetPart,
} from '../api/client'
import {
  STATUS_LABELS,
  formatDate,
  formatDocType,
  formatRelative,
  formatSize,
  isProcessing,
} from '../documents/format'

export const POLL_INTERVAL_MS = 5000
/** Pause after typing before the search runs. */
export const SEARCH_DELAY_MS = 300

const FILTER_KEYS = ['q', 'tag', 'type', 'sort'] as const

/** A select's options, keeping the current value even if no document has it any more. */
function withCurrent(values: FacetValue[], current: string): FacetValue[] {
  return current && !values.some((v) => v.value === current) ? [{ value: current, count: 0 }, ...values] : values
}

function Snippet({ parts }: { parts: SnippetPart[] }) {
  return (
    <span className="snippet small">
      {parts.map((part, index) => (part.match ? <mark key={index}>{part.text}</mark> : <span key={index}>{part.text}</span>))}
    </span>
  )
}

type Upload = { key: number; name: string; state: 'uploading' | 'error'; message?: string }

export function LibraryPage() {
  const [documents, setDocuments] = useState<DocumentSummary[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [uploads, setUploads] = useState<Upload[]>([])
  const [dragging, setDragging] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const nextKey = useRef(0)

  // Search and filters live in the address, so back/forward and shared links work.
  const [params, setParams] = useSearchParams()
  const q = params.get('q') ?? ''
  const tag = params.get('tag') ?? ''
  const docType = params.get('type') ?? ''
  const rawSort = params.get('sort')
  const sort = rawSort === 'newest' || rawSort === 'recent_chat' ? rawSort : ''
  // Without a search, "newest" is the default order and has no separate choice.
  const sortChoice = sort === 'newest' && !q ? '' : sort
  const filtering = Boolean(q || tag || docType)

  const setParam = useCallback(
    (key: (typeof FILTER_KEYS)[number], value: string) => {
      setParams(
        (current) => {
          const next = new URLSearchParams(current)
          if (value) next.set(key, value)
          else next.delete(key)
          return next
        },
        { replace: true },
      )
    },
    [setParams],
  )

  // The box updates at once; the search runs after a pause in typing.
  const [draft, setDraft] = useState(q)
  useEffect(() => {
    if (draft.trim() === q) return
    const timer = setTimeout(() => setParam('q', draft.trim()), SEARCH_DELAY_MS)
    return () => clearTimeout(timer)
  }, [draft, q, setParam])

  function clearFilters() {
    setDraft('')
    setParams(
      (current) => {
        const next = new URLSearchParams(current)
        for (const key of FILTER_KEYS) next.delete(key)
        return next
      },
      { replace: true },
    )
  }

  // Bumping `reload` refetches the list; used for polling.
  const [reload, setReload] = useState(0)
  useEffect(() => {
    let cancelled = false
    listDocuments({ q, tag, doc_type: docType, sort: sort || undefined })
      .then((page) => {
        if (cancelled) return
        setDocuments(page.items)
        setLoadError(null)
      })
      .catch(() => {
        if (!cancelled) setLoadError("Couldn't load your documents. Refresh to try again.")
      })
    return () => {
      cancelled = true
    }
  }, [reload, q, tag, docType, sort])

  // Keep polling while any document is still being processed.
  const processing = documents?.some((d) => isProcessing(d.status))
  useEffect(() => {
    if (!processing) return
    const timer = setTimeout(() => setReload((n) => n + 1), POLL_INTERVAL_MS)
    return () => clearTimeout(timer)
  }, [processing, documents])

  // Recent conversations, for one-click return. Refreshed with the list, so a chat just
  // finished on a document page shows up when you come back.
  const [recentChats, setRecentChats] = useState<RecentChat[]>([])
  useEffect(() => {
    let cancelled = false
    getRecentChats(5)
      .then((chats) => {
        if (!cancelled) setRecentChats(chats)
      })
      .catch(() => {
        // Optional: the library works without it.
      })
    return () => {
      cancelled = true
    }
  }, [])

  // Filter choices; refreshed when processing settles, since analysis adds tags.
  const [facets, setFacets] = useState<Facets>({ tags: [], doc_types: [] })
  useEffect(() => {
    if (processing) return
    let cancelled = false
    getFacets()
      .then((result) => {
        if (!cancelled) setFacets(result)
      })
      .catch(() => {
        // Filters are optional: the library works without them.
      })
    return () => {
      cancelled = true
    }
  }, [processing])

  async function handleFiles(files: FileList | File[]) {
    for (const file of Array.from(files)) {
      const key = nextKey.current++
      const problem = checkFile(file)
      if (problem) {
        setUploads((current) => [...current, { key, name: file.name, state: 'error', message: problem }])
        continue
      }
      setUploads((current) => [...current, { key, name: file.name, state: 'uploading' }])
      try {
        const created = await uploadDocument(file)
        setUploads((current) => current.filter((u) => u.key !== key))
        setDocuments((current) => [created, ...(current ?? [])])
      } catch (error) {
        const message = error instanceof ApiError ? error.message : 'Upload failed. Try again.'
        setUploads((current) =>
          current.map((u) => (u.key === key ? { ...u, state: 'error', message } : u)),
        )
      }
    }
  }

  function onDrop(event: DragEvent) {
    event.preventDefault()
    setDragging(false)
    void handleFiles(event.dataTransfer.files)
  }

  const empty = !filtering && documents !== null && documents.length === 0 && uploads.length === 0
  const noMatches = filtering && documents !== null && documents.length === 0

  return (
    <section>
      <h2>Your library</h2>
      <div
        className={`dropzone${dragging ? ' dragging' : ''}${empty ? '' : ' compact'}`}
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
      >
        {empty && <p className="strong">Upload your first document</p>}
        <p className="muted">
          Drag files here. PDF, Word, text, or Markdown, up to {MAX_UPLOAD_MB} MB.
        </p>
        <button type="button" onClick={() => inputRef.current?.click()}>
          Choose files
        </button>
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          data-testid="file-input"
          accept={ACCEPTED_EXTENSIONS.join(',')}
          onChange={(event) => {
            if (event.target.files) void handleFiles(event.target.files)
            event.target.value = ''
          }}
        />
      </div>

      {!empty && (
        <div className="toolbar" role="search">
          <input
            type="search"
            aria-label="Search your documents"
            placeholder="Search your documents"
            value={draft}
            maxLength={200}
            onChange={(event) => setDraft(event.target.value)}
          />
          <select aria-label="Tag" value={tag} onChange={(event) => setParam('tag', event.target.value)}>
            <option value="">All tags</option>
            {withCurrent(facets.tags, tag).map((t) => (
              <option key={t.value} value={t.value}>
                {t.count ? `${t.value} (${t.count})` : t.value}
              </option>
            ))}
          </select>
          <select aria-label="Type" value={docType} onChange={(event) => setParam('type', event.target.value)}>
            <option value="">All types</option>
            {withCurrent(facets.doc_types, docType).map((t) => (
              <option key={t.value} value={t.value}>
                {formatDocType(t.value)}
                {t.count ? ` (${t.count})` : ''}
              </option>
            ))}
          </select>
          <select aria-label="Order" value={sortChoice} onChange={(event) => setParam('sort', event.target.value)}>
            {q ? (
              <>
                <option value="">Best match</option>
                <option value="newest">Newest</option>
              </>
            ) : (
              <option value="">Newest</option>
            )}
            <option value="recent_chat">Recently chatted</option>
          </select>
        </div>
      )}

      {!filtering && recentChats.length > 0 && (
        <section className="recent-chats" aria-label="Recent chats">
          <h3>Recent chats</h3>
          <ul>
            {recentChats.map((chat) => (
              <li key={chat.document_id}>
                <Link to={`/documents/${chat.document_id}#chat`}>{chat.filename}</Link>
                <span className="muted small"> · {formatRelative(chat.last_chat_at)}</span>
                <br />
                <span className="muted small">“{chat.last_question}”</span>
              </li>
            ))}
          </ul>
        </section>
      )}

      {uploads.length > 0 && (
        <ul className="rows" aria-label="Uploads">
          {uploads.map((upload) => (
            <li key={upload.key} className="row">
              <span>{upload.name}</span>
              {upload.state === 'uploading' ? (
                <span className="badge">Uploading…</span>
              ) : (
                <span className="error">{upload.message}</span>
              )}
            </li>
          ))}
        </ul>
      )}

      {loadError && (
        <p className="error" role="alert">
          {loadError}
        </p>
      )}
      {documents === null && !loadError && <p className="muted">Loading…</p>}

      {noMatches && (
        <div className="no-matches">
          <p className="muted">{q ? `No documents match “${q}”.` : 'No documents match these filters.'}</p>
          <button type="button" onClick={clearFilters}>
            Clear search and filters
          </button>
        </div>
      )}

      {documents && documents.length > 0 && (
        <ul className="rows" aria-label="Documents">
          {documents.map((document) => (
            <li key={document.id} className="row">
              <span>
                <Link to={`/documents/${document.id}`}>{document.filename}</Link>
                <br />
                <span className="muted small">
                  {document.doc_type && `${formatDocType(document.doc_type)} · `}
                  {formatSize(document.size_bytes)} · {formatDate(document.created_at)}
                </span>
                {document.snippet && document.snippet.length > 0 && <Snippet parts={document.snippet} />}
                {document.chat_message_count > 0 && document.last_chat_at && (
                  <Link className="chat-link small" to={`/documents/${document.id}#chat`}>
                    Chat: {document.chat_message_count} messages · Last chat{' '}
                    {formatRelative(document.last_chat_at)}
                  </Link>
                )}
                {document.tags.length > 0 && (
                  <span className="tags small">
                    {document.tags.map((tag) => (
                      <span key={tag} className="tag">
                        {tag}
                      </span>
                    ))}
                  </span>
                )}
                {document.status === 'failed' && document.error && (
                  <>
                    <br />
                    <span className="error small">{document.error}</span>
                  </>
                )}
              </span>
              <span className={`badge ${document.status}`}>{STATUS_LABELS[document.status]}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

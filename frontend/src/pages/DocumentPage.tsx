import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import {
  ApiError,
  deleteDocument,
  getDocument,
  getDocumentText,
  reanalyzeDocument,
  type DocumentDetail,
} from '../api/client'
import { ChatPanel } from '../documents/ChatPanel'
import { STATUS_LABELS, formatDate, formatDocType, formatSize, isProcessing } from '../documents/format'
import { POLL_INTERVAL_MS } from './LibraryPage'

type Load = { state: 'loading' } | { state: 'missing' } | { state: 'error' } | { state: 'ok'; document: DocumentDetail }

function errorText(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback
}

export function DocumentPage() {
  const { documentId = '' } = useParams()
  const navigate = useNavigate()
  const [load, setLoad] = useState<Load>({ state: 'loading' })
  const [actionError, setActionError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const [text, setText] = useState<string | null>(null)
  const [textError, setTextError] = useState<string | null>(null)

  // Bumping `reload` refetches; used for polling while the document is processed.
  const [reload, setReload] = useState(0)
  useEffect(() => {
    let cancelled = false
    getDocument(documentId)
      .then((document) => {
        if (!cancelled) setLoad({ state: 'ok', document })
      })
      .catch((error: unknown) => {
        if (cancelled) return
        setLoad(error instanceof ApiError && error.status === 404 ? { state: 'missing' } : { state: 'error' })
      })
    return () => {
      cancelled = true
    }
  }, [documentId, reload])

  const document = load.state === 'ok' ? load.document : null
  const processing = document !== null && isProcessing(document.status)
  useEffect(() => {
    if (!processing) return
    const timer = setTimeout(() => setReload((n) => n + 1), POLL_INTERVAL_MS)
    return () => clearTimeout(timer)
  }, [processing, document])

  if (load.state === 'loading') return <p className="muted">Loading…</p>
  if (load.state === 'missing') {
    return (
      <section className="centered">
        <h2>Document not found</h2>
        <p className="muted">It may have been deleted, or the link is wrong.</p>
        <Link to="/">← Back to your library</Link>
      </section>
    )
  }
  if (load.state === 'error' || document === null) {
    return (
      <p className="error" role="alert">
        Couldn't load this document. Refresh to try again.
      </p>
    )
  }

  const canReanalyze = !processing && document.char_count > 0

  async function reanalyze(id: string) {
    setBusy(true)
    setActionError(null)
    try {
      setLoad({ state: 'ok', document: await reanalyzeDocument(id) })
    } catch (error) {
      setActionError(errorText(error, "Couldn't start re-analysis. Try again."))
    } finally {
      setBusy(false)
    }
  }

  async function remove(id: string) {
    setBusy(true)
    setActionError(null)
    try {
      await deleteDocument(id)
      navigate('/', { replace: true })
    } catch (error) {
      setActionError(errorText(error, "Couldn't delete the document. Try again."))
      setBusy(false)
    }
  }

  async function showText(id: string) {
    setTextError(null)
    try {
      setText(await getDocumentText(id))
    } catch (error) {
      setTextError(errorText(error, "Couldn't load the text. Try again."))
    }
  }

  const { analysis } = document

  return (
    <article className="document">
      <p>
        <Link to="/">← Library</Link>
      </p>
      <header className="document-header">
        <div>
          <h2>{document.filename}</h2>
          <p className="muted small">
            {document.doc_type && `${formatDocType(document.doc_type)} · `}
            {formatSize(document.size_bytes)} · {formatDate(document.created_at)}
          </p>
        </div>
        <span className={`badge ${document.status}`}>{STATUS_LABELS[document.status]}</span>
      </header>

      <div className="document-columns">
        <div className="document-main">
          <section className="panel" aria-label="Analysis">
            {processing && (
              <p className="muted">Analyzing this document… This usually takes under a minute.</p>
            )}
            {document.status === 'failed' && document.error && (
              <p className="error" role="alert">
                {document.error}
              </p>
            )}
            {analysis && (
              <>
                <h3>Summary</h3>
                <p>{analysis.summary}</p>
                <h3>Key points</h3>
                <ul>
                  {analysis.key_points.map((point, index) => (
                    <li key={index}>{point}</li>
                  ))}
                </ul>
                <h3>Tags</h3>
                <p className="tags">
                  {analysis.tags.map((tag) => (
                    <span key={tag} className="tag">
                      {tag}
                    </span>
                  ))}
                </p>
              </>
            )}
          </section>

          {actionError && (
            <p className="error" role="alert">
              {actionError}
            </p>
          )}

          <div className="actions">
            {canReanalyze && (
              <button type="button" disabled={busy} onClick={() => void reanalyze(document.id)}>
                Re-analyze
              </button>
            )}
            {text === null && document.char_count > 0 && (
              <button type="button" onClick={() => void showText(document.id)}>
                Show extracted text
              </button>
            )}
            {!confirmingDelete && (
              <button type="button" className="danger" disabled={busy} onClick={() => setConfirmingDelete(true)}>
                Delete
              </button>
            )}
          </div>

          {confirmingDelete && (
            <div className="confirm" role="alertdialog" aria-label="Delete document">
              <p>Delete “{document.filename}” with its analysis and chat? This can't be undone.</p>
              <button type="button" className="danger" disabled={busy} onClick={() => void remove(document.id)}>
                Delete permanently
              </button>
              <button type="button" disabled={busy} onClick={() => setConfirmingDelete(false)}>
                Cancel
              </button>
            </div>
          )}

          {textError && <p className="error">{textError}</p>}
          {text !== null && (
            <section className="panel" aria-label="Extracted text">
              <h3>Extracted text</h3>
              <pre className="extracted">{text}</pre>
            </section>
          )}
        </div>
        {document.char_count > 0 && <ChatPanel documentId={document.id} />}
      </div>
    </article>
  )
}

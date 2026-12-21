import { useEffect, useRef, useState, type DragEvent } from 'react'
import {
  ACCEPTED_EXTENSIONS,
  ApiError,
  MAX_UPLOAD_MB,
  checkFile,
  listDocuments,
  uploadDocument,
  type DocumentStatus,
  type DocumentSummary,
} from '../api/client'

export const POLL_INTERVAL_MS = 5000

type Upload = { key: number; name: string; state: 'uploading' | 'error'; message?: string }

const STATUS_LABELS: Record<DocumentStatus, string> = {
  pending: 'Waiting',
  analyzing: 'Analyzing…',
  ready: 'Ready',
  failed: 'Failed',
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function LibraryPage() {
  const [documents, setDocuments] = useState<DocumentSummary[] | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [uploads, setUploads] = useState<Upload[]>([])
  const [dragging, setDragging] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const nextKey = useRef(0)

  // Bumping `reload` refetches the list; used for polling.
  const [reload, setReload] = useState(0)
  useEffect(() => {
    let cancelled = false
    listDocuments()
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
  }, [reload])

  // Keep polling while any document is still being processed.
  const processing = documents?.some((d) => d.status === 'pending' || d.status === 'analyzing')
  useEffect(() => {
    if (!processing) return
    const timer = setTimeout(() => setReload((n) => n + 1), POLL_INTERVAL_MS)
    return () => clearTimeout(timer)
  }, [processing, documents])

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

  const empty = documents !== null && documents.length === 0 && uploads.length === 0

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

      {documents && documents.length > 0 && (
        <ul className="rows" aria-label="Documents">
          {documents.map((document) => (
            <li key={document.id} className="row">
              <span>
                {document.filename}
                <br />
                <span className="muted small">
                  {formatSize(document.size_bytes)} ·{' '}
                  {new Date(document.created_at).toLocaleDateString()}
                </span>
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

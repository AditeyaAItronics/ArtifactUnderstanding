import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { DocumentDetail } from '../api/client'
import { detail, json, mockFetch } from '../test/api'
import { DocumentPage } from './DocumentPage'
import { POLL_INTERVAL_MS } from './LibraryPage'

const ANALYSIS = {
  summary: 'A two-year hosting agreement with a 99.9% uptime commitment.',
  key_points: ['Net-30 payment', 'Auto-renews yearly'],
  tags: ['contract', 'sla'],
  doc_type: 'contract',
  model: 'groq/openai/gpt-oss-120b',
  created_at: '2026-12-21T10:05:00Z',
}

function renderAt(id: string) {
  return render(
    <MemoryRouter initialEntries={[`/documents/${id}`]}>
      <Routes>
        <Route path="/documents/:documentId" element={<DocumentPage />} />
        <Route path="/" element={<p>Library page</p>} />
      </Routes>
    </MemoryRouter>,
  )
}

function serve(document: DocumentDetail, extra?: (url: string, init?: RequestInit) => Response | null) {
  return mockFetch((url, init) => {
    const custom = extra?.(url, init)
    if (custom) return custom
    return url.endsWith('/chat') ? json(200, { messages: [] }) : json(200, document)
  })
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('DocumentPage', () => {
  it('shows the analysis of a ready document', async () => {
    const document = detail({ filename: 'contract.pdf', analysis: ANALYSIS, tags: ANALYSIS.tags, doc_type: 'contract' })
    serve(document)

    renderAt(document.id)

    expect(await screen.findByRole('heading', { name: 'contract.pdf' })).toBeTruthy()
    expect(screen.getByText(ANALYSIS.summary)).toBeTruthy()
    expect(screen.getByText('Net-30 payment')).toBeTruthy()
    expect(screen.getByText('Auto-renews yearly')).toBeTruthy()
    expect(screen.getByText('sla')).toBeTruthy()
    expect(screen.getByText(/^Contract ·/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Re-analyze' })).toBeTruthy()
  })

  it('offers chat next to the analysis, even while the document is still being analyzed', async () => {
    const document = detail({ status: 'analyzing' })
    serve(document)

    renderAt(document.id)

    expect(await screen.findByRole('textbox', { name: 'Your question' })).toBeTruthy()
  })

  it('offers no chat when the file had no text', async () => {
    const scan = detail({ status: 'failed', char_count: 0, error: 'No selectable text.' })
    serve(scan)

    renderAt(scan.id)

    expect(await screen.findByText('No selectable text.')).toBeTruthy()
    expect(screen.queryByRole('textbox', { name: 'Your question' })).toBeNull()
  })

  it('says it is analyzing and polls until the analysis arrives', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const pending = detail({ status: 'analyzing' })
    let current: DocumentDetail = pending
    const fetchMock = mockFetch((url) => (url.endsWith('/chat') ? json(200, { messages: [] }) : json(200, current)))

    renderAt(pending.id)

    expect(await screen.findByText(/Analyzing this document/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Re-analyze' })).toBeNull()
    current = { ...pending, status: 'ready', analysis: ANALYSIS }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    })

    expect(await screen.findByText(ANALYSIS.summary)).toBeTruthy()
    const calls = fetchMock.mock.calls.length
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 2)
    })
    expect(fetchMock.mock.calls.length).toBe(calls)
  })

  it('shows why analysis failed and re-analyzes with the CSRF header', async () => {
    const failed = detail({ status: 'failed', error: 'The AI service is busy right now.' })
    const fetchMock = serve(failed, (_url, init) =>
      init?.method === 'POST' ? json(202, { ...failed, status: 'pending', error: null }) : null,
    )

    renderAt(failed.id)
    fireEvent.click(await screen.findByRole('button', { name: 'Re-analyze' }))

    expect(await screen.findByText(/Analyzing this document/)).toBeTruthy()
    const [url, init] = fetchMock.mock.calls.find(([, i]) => i?.method === 'POST')!
    expect(url).toBe(`/api/documents/${failed.id}/reanalyze`)
    expect(new Headers(init?.headers).get('X-Requested-With')).toBe('fetch')
  })

  it('does not offer re-analysis when the file had no text', async () => {
    const scan = detail({ status: 'failed', char_count: 0, error: "No selectable text." })
    serve(scan)

    renderAt(scan.id)

    expect(await screen.findByText('No selectable text.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: 'Re-analyze' })).toBeNull()
  })

  it('shows a re-analyze refusal from the server', async () => {
    const ready = detail({ analysis: ANALYSIS })
    serve(ready, (_url, init) =>
      init?.method === 'POST' ? json(409, { detail: 'This document is already being analyzed.' }) : null,
    )

    renderAt(ready.id)
    fireEvent.click(await screen.findByRole('button', { name: 'Re-analyze' }))

    expect(await screen.findByText('This document is already being analyzed.')).toBeTruthy()
  })

  it('deletes only after confirmation, then returns to the library', async () => {
    const document = detail({ filename: 'old.pdf', analysis: ANALYSIS })
    const fetchMock = serve(document, (_url, init) =>
      init?.method === 'DELETE' ? new Response(null, { status: 204 }) : null,
    )

    renderAt(document.id)
    fireEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    expect(screen.getByText(/can't be undone/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(fetchMock.mock.calls.some(([, i]) => i?.method === 'DELETE')).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    fireEvent.click(screen.getByRole('button', { name: 'Delete permanently' }))

    expect(await screen.findByText('Library page')).toBeTruthy()
    const [url, init] = fetchMock.mock.calls.find(([, i]) => i?.method === 'DELETE')!
    expect(url).toBe(`/api/documents/${document.id}`)
    expect(new Headers(init?.headers).get('X-Requested-With')).toBe('fetch')
  })

  it('loads the extracted text on request', async () => {
    const document = detail({ analysis: ANALYSIS })
    serve(document, (url) => (url.endsWith('/text') ? json(200, { id: document.id, text: 'Full contract text.' }) : null))

    renderAt(document.id)
    fireEvent.click(await screen.findByRole('button', { name: 'Show extracted text' }))

    expect(await screen.findByText('Full contract text.')).toBeTruthy()
  })

  it('treats a missing or foreign document as not found', async () => {
    mockFetch(() => json(404, { detail: 'Document not found' }))

    renderAt(crypto.randomUUID())

    expect(await screen.findByText('Document not found')).toBeTruthy()
    expect(screen.getByRole('link', { name: /Back to your library/ })).toBeTruthy()
  })
})

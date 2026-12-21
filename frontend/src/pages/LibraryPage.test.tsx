import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { DocumentSummary } from '../api/client'
import { LibraryPage, POLL_INTERVAL_MS } from './LibraryPage'

function doc(overrides: Partial<DocumentSummary>): DocumentSummary {
  return {
    id: crypto.randomUUID(),
    filename: 'contract.pdf',
    mime_type: 'application/pdf',
    size_bytes: 2048,
    char_count: 500,
    status: 'ready',
    error: null,
    created_at: '2026-12-21T10:00:00Z',
    ...overrides,
  }
}

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function page(items: DocumentSummary[]) {
  return json(200, { items, total: items.length, page: 1, page_size: 50 })
}

function mockFetch(handler: (url: string, init?: RequestInit) => Response) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => handler(url, init))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function pick(...files: File[]) {
  fireEvent.change(screen.getByTestId('file-input'), { target: { files } })
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('LibraryPage', () => {
  it('invites the first upload when the library is empty', async () => {
    mockFetch(() => page([]))

    render(<LibraryPage />)

    expect(await screen.findByText('Upload your first document')).toBeTruthy()
  })

  it('lists documents with status labels and failure reasons', async () => {
    mockFetch(() =>
      page([
        doc({ filename: 'contract.pdf', status: 'ready' }),
        doc({ filename: 'handbook.docx', status: 'pending' }),
        doc({
          filename: 'scan.pdf',
          status: 'failed',
          error: "No selectable text. Scanned PDFs aren't supported yet.",
        }),
      ]),
    )

    render(<LibraryPage />)

    const list = await screen.findByRole('list', { name: 'Documents' })
    expect(within(list).getByText('Ready')).toBeTruthy()
    expect(within(list).getByText('Waiting')).toBeTruthy()
    expect(within(list).getByText('Failed')).toBeTruthy()
    expect(within(list).getByText("No selectable text. Scanned PDFs aren't supported yet.")).toBeTruthy()
  })

  it('uploads a file with the CSRF header and adds it to the list', async () => {
    const fetchMock = mockFetch((_url, init) =>
      init?.method === 'POST'
        ? json(201, doc({ filename: 'notes.md', status: 'pending' }))
        : page([]),
    )
    render(<LibraryPage />)
    await screen.findByText('Upload your first document')

    pick(new File(['# Notes'], 'notes.md', { type: 'text/markdown' }))

    const list = await screen.findByRole('list', { name: 'Documents' })
    expect(within(list).getByText('notes.md')).toBeTruthy()
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')!
    expect(post[0]).toBe('/api/documents')
    expect(new Headers(post[1]!.headers).get('X-Requested-With')).toBe('fetch')
    expect(post[1]!.body).toBeInstanceOf(FormData)
  })

  it('rejects unsupported files without contacting the server', async () => {
    const fetchMock = mockFetch(() => page([]))
    render(<LibraryPage />)
    await screen.findByText('Upload your first document')

    pick(new File(['x'], 'photo.png', { type: 'image/png' }))

    expect(
      await screen.findByText('Only PDF, Word (.docx), text, and Markdown files are supported.'),
    ).toBeTruthy()
    expect(fetchMock.mock.calls.every(([, init]) => init?.method !== 'POST')).toBe(true)
  })

  it("shows the server's reason when an upload is refused", async () => {
    mockFetch((_url, init) =>
      init?.method === 'POST'
        ? json(400, { detail: "Password-protected PDFs aren't supported." })
        : page([]),
    )
    render(<LibraryPage />)
    await screen.findByText('Upload your first document')

    pick(new File(['%PDF-'], 'locked.pdf', { type: 'application/pdf' }))

    expect(await screen.findByText("Password-protected PDFs aren't supported.")).toBeTruthy()
  })

  it('polls while documents are processing and stops when they settle', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    let calls = 0
    mockFetch(() => {
      calls += 1
      return page([doc({ status: calls === 1 ? 'pending' : 'ready' })])
    })

    render(<LibraryPage />)
    await screen.findByText('Waiting')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS)
    })

    expect(await screen.findByText('Ready')).toBeTruthy()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS * 3)
    })
    expect(calls).toBe(2)
  })

  it('reports when documents cannot be loaded', async () => {
    mockFetch(() => json(500, { detail: 'boom' }))

    render(<LibraryPage />)

    expect((await screen.findByRole('alert')).textContent).toBe(
      "Couldn't load your documents. Refresh to try again.",
    )
  })
})

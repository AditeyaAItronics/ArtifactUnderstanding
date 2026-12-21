import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router'
import { doc, json, mockFetch, page } from '../test/api'
import { LibraryPage, POLL_INTERVAL_MS } from './LibraryPage'

function pick(...files: File[]) {
  fireEvent.change(screen.getByTestId('file-input'), { target: { files } })
}

function renderPage() {
  return render(
    <MemoryRouter>
      <LibraryPage />
    </MemoryRouter>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('LibraryPage', () => {
  it('invites the first upload when the library is empty', async () => {
    mockFetch(() => page([]))

    renderPage()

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

    renderPage()

    const list = await screen.findByRole('list', { name: 'Documents' })
    expect(within(list).getByText('Ready')).toBeTruthy()
    expect(within(list).getByText('Waiting')).toBeTruthy()
    expect(within(list).getByText('Failed')).toBeTruthy()
    expect(within(list).getByText("No selectable text. Scanned PDFs aren't supported yet.")).toBeTruthy()
  })

  it('links each document to its page and shows its type and tags', async () => {
    const contract = doc({ filename: 'contract.pdf', doc_type: 'research paper', tags: ['sla', 'renewal'] })
    mockFetch(() => page([contract]))

    renderPage()

    const link = await screen.findByRole('link', { name: 'contract.pdf' })
    expect(link.getAttribute('href')).toBe(`/documents/${contract.id}`)
    expect(screen.getByText(/Research paper ·/)).toBeTruthy()
    expect(screen.getByText('sla')).toBeTruthy()
    expect(screen.getByText('renewal')).toBeTruthy()
  })

  it('uploads a file with the CSRF header and adds it to the list', async () => {
    const fetchMock = mockFetch((_url, init) =>
      init?.method === 'POST'
        ? json(201, doc({ filename: 'notes.md', status: 'pending' }))
        : page([]),
    )
    renderPage()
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
    renderPage()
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
    renderPage()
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

    renderPage()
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

    renderPage()

    expect((await screen.findByRole('alert')).textContent).toBe(
      "Couldn't load your documents. Refresh to try again.",
    )
  })
})

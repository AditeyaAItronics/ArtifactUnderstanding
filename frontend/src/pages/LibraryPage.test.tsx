import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter } from 'react-router'
import type { Facets, RecentChat } from '../api/client'
import { doc, json, mockFetch, page } from '../test/api'
import { LibraryPage, POLL_INTERVAL_MS, SEARCH_DELAY_MS } from './LibraryPage'

function pick(...files: File[]) {
  fireEvent.change(screen.getByTestId('file-input'), { target: { files } })
}

const NO_FACETS: Facets = { tags: [], doc_types: [] }

/** Like mockFetch, but answers /api/facets itself; `handler` sees every other request. */
function serveLibrary(
  handler: (url: string, init?: RequestInit) => Response,
  facets = NO_FACETS,
  recent: RecentChat[] = [],
) {
  return mockFetch((url, init) => {
    if (url.startsWith('/api/facets')) return json(200, facets)
    if (url.startsWith('/api/chats/recent')) return json(200, { chats: recent })
    return handler(url, init)
  })
}

function listCalls(fetchMock: ReturnType<typeof mockFetch>): URLSearchParams[] {
  return fetchMock.mock.calls
    .map(([url]) => String(url))
    .filter((url) => url.startsWith('/api/documents?'))
    .map((url) => new URLSearchParams(url.split('?')[1]))
}

function renderPage(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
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
    serveLibrary(() => page([]))

    renderPage()

    expect(await screen.findByText('Upload your first document')).toBeTruthy()
  })

  it('lists documents with status labels and failure reasons', async () => {
    serveLibrary(() =>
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
    serveLibrary(() => page([contract]))

    renderPage()

    const link = await screen.findByRole('link', { name: 'contract.pdf' })
    expect(link.getAttribute('href')).toBe(`/documents/${contract.id}`)
    expect(screen.getByText(/Research paper ·/)).toBeTruthy()
    expect(screen.getByText('sla')).toBeTruthy()
    expect(screen.getByText('renewal')).toBeTruthy()
  })

  it('uploads a file with the CSRF header and adds it to the list', async () => {
    const fetchMock = serveLibrary((_url, init) =>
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
    const fetchMock = serveLibrary(() => page([]))
    renderPage()
    await screen.findByText('Upload your first document')

    pick(new File(['x'], 'photo.png', { type: 'image/png' }))

    expect(
      await screen.findByText('Only PDF, Word (.docx), text, and Markdown files are supported.'),
    ).toBeTruthy()
    expect(fetchMock.mock.calls.every(([, init]) => init?.method !== 'POST')).toBe(true)
  })

  it("shows the server's reason when an upload is refused", async () => {
    serveLibrary((_url, init) =>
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
    serveLibrary(() => {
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
    serveLibrary(() => json(500, { detail: 'boom' }))

    renderPage()

    expect((await screen.findByRole('alert')).textContent).toBe(
      "Couldn't load your documents. Refresh to try again.",
    )
  })

  it('searches as you type and highlights the matching passage', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const hit = doc({
      filename: 'contract.pdf',
      snippet: [
        { text: 'Master agreement. ', match: false },
        { text: 'Uptime', match: true },
        { text: ' commitment <b>99.9%</b>', match: false },
      ],
    })
    const fetchMock = serveLibrary((url) => (url.includes('q=') ? page([hit]) : page([doc({ filename: 'other.pdf' })])))

    renderPage()
    await screen.findByText('other.pdf')
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search your documents' }), {
      target: { value: 'uptime' },
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(SEARCH_DELAY_MS)
    })

    expect(await screen.findByText('contract.pdf')).toBeTruthy()
    const mark = screen.getByText('Uptime')
    expect(mark.tagName).toBe('MARK')
    // Snippet text is shown as text, never parsed as HTML.
    expect(screen.getByText(/commitment <b>99.9%<\/b>/)).toBeTruthy()
    expect(listCalls(fetchMock).at(-1)?.get('q')).toBe('uptime')
  })

  it('filters by tag and type from the facets', async () => {
    const facets: Facets = {
      tags: [{ value: 'contract', count: 2 }],
      doc_types: [{ value: 'research paper', count: 1 }],
    }
    const fetchMock = serveLibrary(() => page([doc()]), facets)

    renderPage()
    const tagFilter = await screen.findByRole('combobox', { name: 'Tag' })
    await screen.findByRole('option', { name: 'contract (2)' })
    fireEvent.change(tagFilter, { target: { value: 'contract' } })
    fireEvent.change(screen.getByRole('combobox', { name: 'Type' }), {
      target: { value: 'research paper' },
    })

    await vi.waitFor(() => {
      const last = listCalls(fetchMock).at(-1)
      expect(last?.get('tag')).toBe('contract')
      expect(last?.get('doc_type')).toBe('research paper')
    })
    expect(screen.getByRole('option', { name: 'Research paper (1)' })).toBeTruthy()
  })

  it('reads the search from the address and offers to clear an empty result', async () => {
    const fetchMock = serveLibrary((url) => (url.includes('q=') ? page([]) : page([doc({ filename: 'all.pdf' })])))

    renderPage('/?q=nothing&tag=sla')

    expect(await screen.findByText(/No documents match/)).toBeTruthy()
    expect((screen.getByRole('searchbox', { name: 'Search your documents' }) as HTMLInputElement).value).toBe('nothing')
    expect(listCalls(fetchMock)[0].get('tag')).toBe('sla')
    expect(screen.queryByText('Upload your first document')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Clear search and filters' }))
    expect(await screen.findByText('all.pdf')).toBeTruthy()
  })

  it('offers best match only while searching, and recently chatted always', async () => {
    const fetchMock = serveLibrary(() => page([doc()]))

    renderPage('/?q=uptime')
    const sort = await screen.findByRole('combobox', { name: 'Order' })
    expect(screen.getByRole('option', { name: 'Best match' })).toBeTruthy()
    fireEvent.change(sort, { target: { value: 'newest' } })
    await vi.waitFor(() => expect(listCalls(fetchMock).at(-1)?.get('sort')).toBe('newest'))
    cleanup()

    renderPage('/')
    const plain = await screen.findByRole('combobox', { name: 'Order' })
    expect(screen.queryByRole('option', { name: 'Best match' })).toBeNull()
    fireEvent.change(plain, { target: { value: 'recent_chat' } })
    await vi.waitFor(() => expect(listCalls(fetchMock).at(-1)?.get('sort')).toBe('recent_chat'))
  })

  it('shows chat activity on a row and links to its chat', async () => {
    const chatted = doc({
      filename: 'contract.pdf',
      chat_message_count: 4,
      last_chat_at: new Date(Date.now() - 2 * 86_400_000).toISOString(),
    })
    serveLibrary(() => page([chatted, doc({ filename: 'quiet.pdf' })]))

    renderPage()

    const link = await screen.findByRole('link', { name: /4 messages · Last chat 2 days ago/ })
    expect(link.getAttribute('href')).toBe(`/documents/${chatted.id}#chat`)
    expect(screen.getAllByRole('link', { name: /messages/ })).toHaveLength(1)
  })

  it('lists recent chats and hides the panel while filtering', async () => {
    const recent: RecentChat[] = [
      {
        document_id: 'd1',
        filename: 'vendor-contract.pdf',
        last_chat_at: new Date(Date.now() - 3 * 3_600_000).toISOString(),
        chat_message_count: 6,
        last_question: 'When can either party terminate?',
      },
    ]
    serveLibrary(() => page([doc()]), NO_FACETS, recent)

    renderPage()

    const panel = await screen.findByRole('region', { name: 'Recent chats' })
    const link = within(panel).getByRole('link', { name: /vendor-contract\.pdf/ })
    expect(link.getAttribute('href')).toBe('/documents/d1#chat')
    expect(within(panel).getByText(/When can either party terminate\?/)).toBeTruthy()
    expect(within(panel).getByText(/3 hours ago/)).toBeTruthy()

    cleanup()
    serveLibrary(() => page([doc()]), NO_FACETS, recent)
    renderPage('/?q=anything')
    await screen.findByRole('list', { name: 'Documents' })
    expect(screen.queryByRole('region', { name: 'Recent chats' })).toBeNull()
  })

  it('hides the recent chats panel until there is a chat', async () => {
    serveLibrary(() => page([doc()]))

    renderPage()

    await screen.findByRole('list', { name: 'Documents' })
    expect(screen.queryByRole('region', { name: 'Recent chats' })).toBeNull()
  })
})

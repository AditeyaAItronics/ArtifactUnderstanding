import { vi } from 'vitest'
import type { DocumentDetail, DocumentSummary } from '../api/client'

export function doc(overrides: Partial<DocumentSummary> = {}): DocumentSummary {
  return {
    id: crypto.randomUUID(),
    filename: 'contract.pdf',
    mime_type: 'application/pdf',
    size_bytes: 2048,
    char_count: 500,
    status: 'ready',
    error: null,
    created_at: '2026-12-21T10:00:00Z',
    tags: [],
    doc_type: null,
    chat_message_count: 0,
    last_chat_at: null,
    ...overrides,
  }
}

export function detail(overrides: Partial<DocumentDetail> = {}): DocumentDetail {
  return { ...doc(), analysis: null, ...overrides }
}

export function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

export function page(items: DocumentSummary[]): Response {
  return json(200, { items, total: items.length, page: 1, page_size: 50 })
}

export function mockFetch(handler: (url: string, init?: RequestInit) => Response) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => handler(url, init))
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

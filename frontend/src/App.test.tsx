import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

function mockFetch(status: number, body: unknown) {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'Content-Type': 'application/json' },
    }),
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('App', () => {
  it('shows backend and database status from /api/health', async () => {
    const fetchMock = mockFetch(200, { status: 'ok', database: 'ok' })

    render(<App />)

    expect(await screen.findByText('Backend: ok · Database: ok')).toBeTruthy()
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/health')
    expect(new Headers(init.headers).get('X-Requested-With')).toBe('fetch')
    expect(init.credentials).toBe('same-origin')
  })

  it('shows an error when the backend reports a failure', async () => {
    mockFetch(500, { detail: 'boom' })

    render(<App />)

    expect(await screen.findByText('Backend error: boom')).toBeTruthy()
  })
})

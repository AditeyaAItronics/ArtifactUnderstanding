import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

const PRIYA = {
  id: '6f1c2c1e-0000-4000-8000-000000000001',
  email: 'priya@example.com',
  name: 'Priya A',
  avatar_url: null,
}

type Handler = (init: RequestInit | undefined) => Response

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function mockApi(routes: Record<string, Handler>) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const handler = routes[`${init?.method ?? 'GET'} ${url}`]
    if (handler) return handler(init)
    if (url.startsWith('/api/documents')) {
      return json(200, { items: [], total: 0, page: 1, page_size: 50 })
    }
    return json(404, { detail: 'Not found' })
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('authentication', () => {
  it('sends a signed-out visitor to the login page', async () => {
    mockApi({ 'GET /api/me': () => json(401, { detail: 'Not signed in' }) })

    renderAt('/')

    const link = await screen.findByRole('link', { name: 'Sign in with Google' })
    expect(link.getAttribute('href')).toBe('/api/auth/google/login')
  })

  it('shows the library and the user once signed in', async () => {
    mockApi({ 'GET /api/me': () => json(200, PRIYA) })

    renderAt('/')

    expect(await screen.findByRole('heading', { name: 'Your library' })).toBeTruthy()
    expect(screen.getByText('Priya A')).toBeTruthy()
  })

  it('sends the CSRF header and same-origin credentials', async () => {
    const fetchMock = mockApi({ 'GET /api/me': () => json(200, PRIYA) })

    renderAt('/')
    await screen.findByText('Priya A')

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit]
    expect(new Headers(init.headers).get('X-Requested-With')).toBe('fetch')
    expect(init.credentials).toBe('same-origin')
  })

  it('signs out through POST /api/auth/logout and returns to login', async () => {
    const fetchMock = mockApi({
      'GET /api/me': () => json(200, PRIYA),
      'POST /api/auth/logout': () => new Response(null, { status: 204 }),
    })

    renderAt('/')
    fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }))

    expect(await screen.findByRole('link', { name: 'Sign in with Google' })).toBeTruthy()
    expect(fetchMock.mock.calls.some(([url, init]) => url === '/api/auth/logout' && init?.method === 'POST')).toBe(true)
  })

  it('redirects a signed-in user away from the login page', async () => {
    mockApi({ 'GET /api/me': () => json(200, PRIYA) })

    renderAt('/login')

    expect(await screen.findByRole('heading', { name: 'Your library' })).toBeTruthy()
  })

  it.each([
    ['cancelled', 'Sign-in was cancelled.'],
    ['failed', "Sign-in didn't work. Try again."],
  ])('explains a %s sign-in', async (code, message) => {
    mockApi({ 'GET /api/me': () => json(401, { detail: 'Not signed in' }) })

    renderAt(`/login?error=${code}`)

    expect((await screen.findByRole('alert')).textContent).toBe(message)
  })

  it('shows a not-found page for unknown routes', async () => {
    mockApi({ 'GET /api/me': () => json(200, PRIYA) })

    renderAt('/documents/does-not-exist')

    expect(await screen.findByRole('heading', { name: 'Page not found' })).toBeTruthy()
  })

  it('tells the user when the server is unreachable', async () => {
    mockApi({ 'GET /api/me': () => json(500, { detail: 'boom' }) })

    renderAt('/')

    expect(await screen.findByText("Couldn't reach the server. Refresh to try again.")).toBeTruthy()
  })
})

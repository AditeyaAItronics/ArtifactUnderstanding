// Typed client for the backend API. Same origin: cookies go automatically.
// Every request carries X-Requested-With, which the backend requires on
// mutating requests as CSRF defence (browsers can't add it cross-site without CORS).

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  headers.set('X-Requested-With', 'fetch')
  headers.set('Accept', 'application/json')

  const response = await fetch(`/api${path}`, {
    ...init,
    headers,
    credentials: 'same-origin',
  })

  if (response.status === 204) {
    return undefined as T
  }
  const body: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    throw new ApiError(response.status, errorMessage(body) ?? response.statusText)
  }
  return body as T
}

function errorMessage(body: unknown): string | null {
  if (body && typeof body === 'object' && 'detail' in body && typeof body.detail === 'string') {
    return body.detail
  }
  return null
}

export type Health = {
  status: 'ok' | 'degraded'
  database: 'ok' | 'unavailable' | 'not_configured'
}

export function getHealth(): Promise<Health> {
  return apiFetch<Health>('/health')
}

export type User = {
  id: string
  email: string
  name: string
  avatar_url: string | null
}

/** The signed-in user, or null when signed out. */
export async function getMe(): Promise<User | null> {
  try {
    return await apiFetch<User>('/me')
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return null
    throw error
  }
}

export function logout(): Promise<void> {
  return apiFetch<void>('/auth/logout', { method: 'POST' })
}

/** Full-page navigation: the backend redirects to Google and back. */
export const GOOGLE_LOGIN_URL = '/api/auth/google/login'

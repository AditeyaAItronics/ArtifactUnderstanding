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

export type DocumentStatus = 'pending' | 'analyzing' | 'ready' | 'failed'

export type DocumentSummary = {
  id: string
  filename: string
  mime_type: string
  size_bytes: number
  char_count: number
  status: DocumentStatus
  error: string | null
  created_at: string
  /** From the analysis; empty until the document is analyzed. */
  tags: string[]
  doc_type: string | null
  /** Search results only: the best-matching passage as plain-text parts. */
  snippet?: SnippetPart[] | null
  chat_message_count: number
  last_chat_at: string | null
}

export type SnippetPart = { text: string; match: boolean }

export type Analysis = {
  summary: string
  key_points: string[]
  tags: string[]
  doc_type: string
  model: string
  created_at: string
}

export type DocumentDetail = DocumentSummary & { analysis: Analysis | null }

export type DocumentPage = {
  items: DocumentSummary[]
  total: number
  page: number
  page_size: number
}

export const DOCUMENTS_PAGE_SIZE = 50

export type LibraryQuery = {
  q?: string
  tag?: string
  doc_type?: string
  sort?: 'newest' | 'recent_chat'
}

export function listDocuments(query: LibraryQuery = {}): Promise<DocumentPage> {
  const params = new URLSearchParams({ page_size: String(DOCUMENTS_PAGE_SIZE) })
  for (const [key, value] of Object.entries(query)) {
    if (value) params.set(key, value)
  }
  return apiFetch<DocumentPage>(`/documents?${params}`)
}

export type FacetValue = { value: string; count: number }
export type Facets = { tags: FacetValue[]; doc_types: FacetValue[] }

export function getFacets(): Promise<Facets> {
  return apiFetch<Facets>('/facets')
}

export function uploadDocument(file: File): Promise<DocumentSummary> {
  const body = new FormData()
  body.append('file', file)
  // No Content-Type header: the browser sets the multipart boundary.
  return apiFetch<DocumentSummary>('/documents', { method: 'POST', body })
}

export function getDocument(id: string): Promise<DocumentDetail> {
  return apiFetch<DocumentDetail>(`/documents/${encodeURIComponent(id)}`)
}

export async function getDocumentText(id: string): Promise<string> {
  const body = await apiFetch<{ text: string }>(`/documents/${encodeURIComponent(id)}/text`)
  return body.text
}

export function reanalyzeDocument(id: string): Promise<DocumentDetail> {
  return apiFetch<DocumentDetail>(`/documents/${encodeURIComponent(id)}/reanalyze`, {
    method: 'POST',
  })
}

export type ChatMessage = {
  id: string
  role: 'user' | 'assistant'
  content: string
  created_at: string
}

export const MAX_CHAT_MESSAGE_CHARS = 2000

export async function getChat(documentId: string): Promise<ChatMessage[]> {
  const body = await apiFetch<{ messages: ChatMessage[] }>(
    `/documents/${encodeURIComponent(documentId)}/chat`,
  )
  return body.messages
}

export function sendChat(
  documentId: string,
  message: string,
): Promise<{ question: ChatMessage; answer: ChatMessage }> {
  return apiFetch(`/documents/${encodeURIComponent(documentId)}/chat`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ message }),
  })
}

export function clearChat(documentId: string): Promise<void> {
  return apiFetch<void>(`/documents/${encodeURIComponent(documentId)}/chat`, { method: 'DELETE' })
}

export type RecentChat = {
  document_id: string
  filename: string
  last_chat_at: string
  chat_message_count: number
  last_question: string
}

export async function getRecentChats(limit = 5): Promise<RecentChat[]> {
  const body = await apiFetch<{ chats: RecentChat[] }>(`/chats/recent?limit=${limit}`)
  return body.chats
}

export function deleteDocument(id: string): Promise<void> {
  return apiFetch<void>(`/documents/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

// Mirrors the server's checks so obvious mistakes fail fast; the server stays authoritative.
export const MAX_UPLOAD_MB = 10
export const ACCEPTED_EXTENSIONS = ['.pdf', '.docx', '.txt', '.md', '.markdown']

export function checkFile(file: File): string | null {
  const name = file.name.toLowerCase()
  if (!ACCEPTED_EXTENSIONS.some((extension) => name.endsWith(extension))) {
    return 'Only PDF, Word (.docx), text, and Markdown files are supported.'
  }
  if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
    return `Files can be up to ${MAX_UPLOAD_MB} MB.`
  }
  if (file.size === 0) {
    return 'This file is empty.'
  }
  return null
}

import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { ChatMessage } from '../api/client'
import { json, mockFetch } from '../test/api'
import { ChatPanel } from './ChatPanel'

const ID = 'doc-1'

function message(role: 'user' | 'assistant', content: string): ChatMessage {
  return { id: crypto.randomUUID(), role, content, created_at: '2026-12-21T10:00:00Z' }
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('ChatPanel', () => {
  it('shows earlier messages and an invitation when there are none', async () => {
    mockFetch(() => json(200, { messages: [message('user', 'Old question'), message('assistant', 'Old answer')] }))

    render(<ChatPanel documentId={ID} />)

    expect(await screen.findByText('Old question')).toBeTruthy()
    expect(screen.getByText('Old answer')).toBeTruthy()

    cleanup()
    mockFetch(() => json(200, { messages: [] }))
    render(<ChatPanel documentId={ID} />)
    expect(await screen.findByText(/Ask a question about this document/)).toBeTruthy()
  })

  it('sends a question with the CSRF header and shows the answer', async () => {
    const question = message('user', 'When is payment due?')
    const answer = message('assistant', 'Within 30 days.')
    const fetchMock = mockFetch((_url, init) =>
      init?.method === 'POST' ? json(200, { question, answer }) : json(200, { messages: [] }),
    )

    render(<ChatPanel documentId={ID} />)
    const box = await screen.findByRole('textbox', { name: 'Your question' })
    fireEvent.change(box, { target: { value: '  When is payment due?  ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    expect(await screen.findByText('Within 30 days.')).toBeTruthy()
    expect(screen.getByText('When is payment due?')).toBeTruthy()
    expect((box as HTMLTextAreaElement).value).toBe('')
    const [url, init] = fetchMock.mock.calls.find(([, i]) => i?.method === 'POST')!
    expect(url).toBe(`/api/documents/${ID}/chat`)
    expect(new Headers(init?.headers).get('X-Requested-With')).toBe('fetch')
    expect(JSON.parse(String(init?.body))).toEqual({ message: 'When is payment due?' })
  })

  it('sends on Enter and keeps a new line on Shift+Enter', async () => {
    const fetchMock = mockFetch((_url, init) =>
      init?.method === 'POST'
        ? json(200, { question: message('user', 'Hi'), answer: message('assistant', 'Hello') })
        : json(200, { messages: [] }),
    )

    render(<ChatPanel documentId={ID} />)
    const box = await screen.findByRole('textbox', { name: 'Your question' })
    fireEvent.change(box, { target: { value: 'Hi' } })
    fireEvent.keyDown(box, { key: 'Enter', shiftKey: true })
    expect(fetchMock.mock.calls.some(([, i]) => i?.method === 'POST')).toBe(false)
    fireEvent.keyDown(box, { key: 'Enter' })

    expect(await screen.findByText('Hello')).toBeTruthy()
  })

  it('keeps the typed question and explains when the AI fails', async () => {
    mockFetch((_url, init) =>
      init?.method === 'POST'
        ? json(503, { detail: 'The AI service is busy. Try again in a moment.' })
        : json(200, { messages: [] }),
    )

    render(<ChatPanel documentId={ID} />)
    const box = await screen.findByRole('textbox', { name: 'Your question' })
    fireEvent.change(box, { target: { value: 'Will this survive?' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))

    expect(await screen.findByText('The AI service is busy. Try again in a moment.')).toBeTruthy()
    expect((box as HTMLTextAreaElement).value).toBe('Will this survive?')
    expect(screen.queryByText('Will this survive?', { selector: 'p' })).toBeNull()
  })

  it('does not send an empty question', async () => {
    const fetchMock = mockFetch(() => json(200, { messages: [] }))

    render(<ChatPanel documentId={ID} />)
    await screen.findByRole('textbox', { name: 'Your question' })

    expect((screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement).disabled).toBe(true)
    expect(fetchMock.mock.calls.length).toBe(1)
  })

  it('clears the conversation only after confirmation', async () => {
    const fetchMock = mockFetch((_url, init) =>
      init?.method === 'DELETE'
        ? new Response(null, { status: 204 })
        : json(200, { messages: [message('user', 'Q'), message('assistant', 'A')] }),
    )

    render(<ChatPanel documentId={ID} />)
    fireEvent.click(await screen.findByRole('button', { name: 'Clear chat' }))
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(fetchMock.mock.calls.some(([, i]) => i?.method === 'DELETE')).toBe(false)

    fireEvent.click(screen.getByRole('button', { name: 'Clear chat' }))
    fireEvent.click(screen.getByRole('button', { name: 'Clear all messages' }))

    expect(await screen.findByText(/Ask a question about this document/)).toBeTruthy()
    const [url, init] = fetchMock.mock.calls.find(([, i]) => i?.method === 'DELETE')!
    expect(url).toBe(`/api/documents/${ID}/chat`)
    expect(new Headers(init?.headers).get('X-Requested-With')).toBe('fetch')
  })

  it('shows **bold** as bold and leaves everything else as typed', async () => {
    mockFetch(() => json(200, { messages: [message('assistant', 'Due in **30 days**, not **60**. 2 * 3 = 6')] }))

    const { container } = render(<ChatPanel documentId={ID} />)

    await screen.findByText(/Due in/)
    expect([...container.querySelectorAll('strong')].map((node) => node.textContent)).toEqual(['30 days', '60'])
    expect(container.textContent).toContain('2 * 3 = 6')
    expect(container.textContent).not.toContain('**')
  })

  it('shows messages as text, never as HTML', async () => {
    mockFetch(() => json(200, { messages: [message('assistant', '<img src=x onerror=alert(1)> **bold**')] }))

    const { container } = render(<ChatPanel documentId={ID} />)

    expect(await screen.findByText(/<img src=x/)).toBeTruthy()
    expect(container.querySelector('img')).toBeNull()
  })
})

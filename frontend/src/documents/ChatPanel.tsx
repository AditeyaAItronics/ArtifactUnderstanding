import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import {
  ApiError,
  MAX_CHAT_MESSAGE_CHARS,
  clearChat,
  getChat,
  sendChat,
  type ChatMessage,
} from '../api/client'

/** Only **bold** is styled; everything else stays as typed. Built as elements, never as HTML. */
function Inline({ text }: { text: string }) {
  return (
    <>
      {text.split(/\*\*([^*\n]+)\*\*/).map((part, index) =>
        index % 2 === 1 ? <strong key={index}>{part}</strong> : part,
      )}
    </>
  )
}

/** Questions about one document. Messages are rendered as text, never as HTML. */
export function ChatPanel({ documentId }: { documentId: string }) {
  const [messages, setMessages] = useState<ChatMessage[] | null>(null)
  const [loadError, setLoadError] = useState(false)
  const [draft, setDraft] = useState('')
  const [pending, setPending] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [confirmingClear, setConfirmingClear] = useState(false)
  const bottom = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let cancelled = false
    getChat(documentId)
      .then((history) => {
        if (!cancelled) setMessages(history)
      })
      .catch(() => {
        if (!cancelled) setLoadError(true)
      })
    return () => {
      cancelled = true
    }
  }, [documentId])

  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: 'nearest' })
  }, [messages, pending])

  async function send() {
    const message = draft.trim()
    if (!message || pending !== null) return
    setPending(message)
    setError(null)
    try {
      const reply = await sendChat(documentId, message)
      setMessages((current) => [...(current ?? []), reply.question, reply.answer])
      setDraft('')
    } catch (failure) {
      // The question stays in the box so it can be sent again.
      setError(failure instanceof ApiError ? failure.message : "Couldn't reach the server. Try again.")
    } finally {
      setPending(null)
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault()
      void send()
    }
  }

  async function clear() {
    setError(null)
    try {
      await clearChat(documentId)
      setMessages([])
      setConfirmingClear(false)
    } catch (failure) {
      setError(failure instanceof ApiError ? failure.message : "Couldn't clear the chat. Try again.")
    }
  }

  const empty = messages !== null && messages.length === 0 && pending === null

  return (
    <section className="panel chat" id="chat" aria-label="Chat">
      <div className="chat-header">
        <h3>Ask this document</h3>
        {messages !== null && messages.length > 0 && !confirmingClear && (
          <button type="button" className="link-button" onClick={() => setConfirmingClear(true)}>
            Clear chat
          </button>
        )}
      </div>

      {confirmingClear && (
        <div className="confirm" role="alertdialog" aria-label="Clear chat">
          <p>Delete every message in this conversation? This can't be undone.</p>
          <button type="button" className="danger" onClick={() => void clear()}>
            Clear all messages
          </button>
          <button type="button" onClick={() => setConfirmingClear(false)}>
            Cancel
          </button>
        </div>
      )}

      {loadError && (
        <p className="error" role="alert">
          Couldn't load the conversation. Refresh to try again.
        </p>
      )}
      {messages === null && !loadError && <p className="muted">Loading…</p>}
      {empty && (
        <p className="muted">
          Ask a question about this document. Answers come only from its text, with quotes.
        </p>
      )}

      <div className="messages" aria-live="polite">
        {messages?.map((message) => (
          <p key={message.id} className={`message ${message.role}`}>
            <Inline text={message.content} />
          </p>
        ))}
        {pending !== null && (
          <>
            <p className="message user">{pending}</p>
            <p className="message assistant muted">Thinking…</p>
          </>
        )}
        <div ref={bottom} />
      </div>

      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}

      <div className="composer">
        <textarea
          aria-label="Your question"
          placeholder="Ask a question"
          rows={2}
          maxLength={MAX_CHAT_MESSAGE_CHARS}
          value={draft}
          disabled={pending !== null}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={onKeyDown}
        />
        <button type="button" disabled={!draft.trim() || pending !== null} onClick={() => void send()}>
          Send
        </button>
      </div>
    </section>
  )
}

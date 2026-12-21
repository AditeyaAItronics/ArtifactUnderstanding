import { useEffect, useState } from 'react'
import { ApiError, getHealth, type Health } from './api/client'

type HealthState =
  | { kind: 'loading' }
  | { kind: 'ready'; health: Health }
  | { kind: 'error'; message: string }

export default function App() {
  const [state, setState] = useState<HealthState>({ kind: 'loading' })

  useEffect(() => {
    let cancelled = false
    getHealth()
      .then((health) => !cancelled && setState({ kind: 'ready', health }))
      .catch((error: unknown) => {
        if (cancelled) return
        const message = error instanceof ApiError ? error.message : 'Backend unreachable'
        setState({ kind: 'error', message })
      })
    return () => {
      cancelled = true
    }
  }, [])

  return (
    <main className="shell">
      <h1>ArtifactUnderstanding</h1>
      <p>Upload documents, get an AI analysis, chat with them, search your library.</p>
      <p className="status" role="status">
        {state.kind === 'loading' && 'Checking backend…'}
        {state.kind === 'ready' &&
          `Backend: ${state.health.status} · Database: ${state.health.database}`}
        {state.kind === 'error' && `Backend error: ${state.message}`}
      </p>
    </main>
  )
}

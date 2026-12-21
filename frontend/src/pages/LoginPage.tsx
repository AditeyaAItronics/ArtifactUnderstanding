import { Navigate, useSearchParams } from 'react-router'
import { GOOGLE_LOGIN_URL } from '../api/client'
import { useAuth } from '../auth/useAuth'

const ERRORS: Record<string, string> = {
  cancelled: 'Sign-in was cancelled.',
  failed: "Sign-in didn't work. Try again.",
}

export function LoginPage() {
  const { auth } = useAuth()
  const [params] = useSearchParams()
  if (auth.status === 'signed-in') return <Navigate to="/" replace />

  const error = ERRORS[params.get('error') ?? '']
  return (
    <main className="login">
      <h1>ArtifactUnderstanding</h1>
      <p className="muted">
        Upload documents. Get a summary. Ask questions. Your library stays private to you.
      </p>
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      <a className="button" href={GOOGLE_LOGIN_URL}>
        Sign in with Google
      </a>
    </main>
  )
}

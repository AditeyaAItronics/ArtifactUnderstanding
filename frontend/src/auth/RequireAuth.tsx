import { Navigate, Outlet } from 'react-router'
import { useAuth } from './useAuth'

export function RequireAuth() {
  const { auth } = useAuth()
  if (auth.status === 'loading') return <p className="centered muted">Loading…</p>
  if (auth.status === 'error') {
    return <p className="centered muted">Couldn't reach the server. Refresh to try again.</p>
  }
  if (auth.status === 'signed-out') return <Navigate to="/login" replace />
  return <Outlet />
}

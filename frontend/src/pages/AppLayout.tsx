import { useState } from 'react'
import { Link, Outlet } from 'react-router'
import { useAuth } from '../auth/useAuth'

export function AppLayout() {
  const { auth, signOut } = useAuth()
  const [signingOut, setSigningOut] = useState(false)
  if (auth.status !== 'signed-in') return null
  const { user } = auth

  async function handleSignOut() {
    setSigningOut(true)
    try {
      await signOut()
    } finally {
      setSigningOut(false)
    }
  }

  return (
    <>
      <header className="topbar">
        <Link to="/" className="brand">
          ArtifactUnderstanding
        </Link>
        <div className="account">
          {user.avatar_url ? (
            <img className="avatar" src={user.avatar_url} alt="" referrerPolicy="no-referrer" />
          ) : (
            <span className="avatar initials" aria-hidden="true">
              {user.name.slice(0, 1).toUpperCase()}
            </span>
          )}
          <span>{user.name}</span>
          <button type="button" onClick={handleSignOut} disabled={signingOut}>
            Sign out
          </button>
        </div>
      </header>
      <main className="shell">
        <Outlet />
      </main>
    </>
  )
}

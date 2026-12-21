import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { getMe, logout } from '../api/client'
import { AuthContext, type AuthState } from './context'

export function AuthProvider({ children }: { children: ReactNode }) {
  const [auth, setAuth] = useState<AuthState>({ status: 'loading' })

  useEffect(() => {
    let cancelled = false
    getMe()
      .then((user) => {
        if (cancelled) return
        setAuth(user ? { status: 'signed-in', user } : { status: 'signed-out' })
      })
      .catch(() => !cancelled && setAuth({ status: 'error' }))
    return () => {
      cancelled = true
    }
  }, [])

  const signOut = useCallback(async () => {
    await logout()
    setAuth({ status: 'signed-out' })
  }, [])

  const value = useMemo(() => ({ auth, signOut }), [auth, signOut])
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

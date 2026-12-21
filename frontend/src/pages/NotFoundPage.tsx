import { Link } from 'react-router'

export function NotFoundPage() {
  return (
    <section className="centered">
      <h2>Page not found</h2>
      <p className="muted">It may have been deleted, or the link is wrong.</p>
      <Link to="/">Back to your library</Link>
    </section>
  )
}

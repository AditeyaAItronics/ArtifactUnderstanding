# ArtifactUnderstanding

Multi-tenant document analysis service. Each user signs in with Google, uploads documents
(PDF, DOCX, TXT, Markdown), gets an AI analysis, chats with a document, and searches their
own library. No user can see another user's data.

- **Frontend:** React + TypeScript (Vite)
- **Backend:** Python 3.12, FastAPI, Google ADK 2.x with Groq (via LiteLLM)
- **Database:** PostgreSQL with Row-Level Security
- **Hosting:** Railway — one service (FastAPI serves the built frontend) + Railway Postgres

Design and milestones: [docs/plans/2026-12-20-artifact-understanding-plan.md](docs/plans/2026-12-20-artifact-understanding-plan.md).

**Branching:** all work happens on `dev`. No feature branches.

## Status

- Milestone 1 (skeleton): health endpoint, SPA serving, Docker image, CI.
- Milestone 2 (database and tenancy): SQLAlchemy models, Alembic migrations, restricted
  `app_tenant` role, Row-Level Security on every user-owned table, tenant-scoped sessions.
- Milestone 3 (Google sign-in): OAuth authorization-code flow with PKCE, signed session
  cookie, `/api/me`, logout, CSRF header check, login page and signed-in app shell.
- Milestone 4 (upload and extraction): PDF, Word, text and Markdown uploads, type and size
  checks, text extraction, chunking, library page with drag-and-drop and status polling.
- Milestone 5 (analysis): each upload gets a summary, key points, tags and a document type
  from a Google ADK agent on Groq, in a background worker. Long documents are summarized in
  sections first. Document page with the analysis, re-analyze, extracted text and delete.

- Milestone 6 (search): search box on the library with ranked results and highlighted
  passages, filters by tag and type, and "Best match" or "Newest" order. Search and filters
  live in the page address, so back/forward and shared links keep them.

- Milestone 7 (chat): ask questions about one document and get answers from its text only,
  with quotes. Conversations are saved per document and can be cleared. The library shows
  chat activity on each row, a "Recently chatted" order, and a Recent chats panel.

- Milestone 8 (hardening): per-user rate limits, a strict security-header policy, request
  ids and a generic 500 page, request logs without query strings, and clearer "AI busy"
  messages that tell a daily cap from a per-minute limit.

Deployment comes next.

## Google sign-in setup

1. Google Cloud Console, APIs and Services, Credentials, **Create OAuth client ID**,
   type **Web application** (configure the consent screen first if asked; scopes
   `openid`, `email`, `profile`).
2. Authorized redirect URIs, one per place you sign in from:
   - `http://localhost:5173/api/auth/google/callback` (Vite dev server)
   - `http://localhost:8000/api/auth/google/callback` (backend serving the built app)
   - `https://<your-app>.up.railway.app/api/auth/google/callback` (Railway, after first deploy)
3. Put the client ID and secret, plus a generated `SESSION_SECRET`, in `backend/.env`
   (see `.env.example`) and in Railway's service variables. Never commit them.
4. `PUBLIC_BASE_URL` must be the origin you browse from; the redirect URI is built from it.

Until `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `SESSION_SECRET` (32+ characters) are
all set, sign-in returns 503 and the rest of the app still runs.

## Tenant isolation

Request handlers open database sessions with `tenant_session(sessionmaker, user_id)`
(`backend/app/db/tenant.py`). Each transaction switches to the `app_tenant` role and sets
`app.user_id`; Postgres Row-Level Security then returns and accepts only that user's rows,
even for a query that forgets its own `user_id` filter. Missing context fails closed.
`system_session` (unrestricted) is reserved for sign-in and the startup recovery job.

## Layout

```
backend/    FastAPI app (app/), Alembic migrations (migrations/), tests (tests/), uv project
frontend/   Vite React TypeScript app
Dockerfile  multi-stage: builds frontend, then Python runtime serving API + static files
railway.toml  Railway build/deploy config (healthcheck /api/health)
docker-compose.yml  local Postgres
```

## Prerequisites

- Python 3.12 and [uv](https://docs.astral.sh/uv/)
- Node.js 24+ and npm
- Docker (optional locally — for Postgres and building the image)

## Local development

```powershell
# 1. Database
docker compose up -d

# 2. Backend on http://localhost:8000
cd backend
copy .env.example .env
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000 --no-access-log

# 3. Frontend on http://localhost:5173 (proxies /api to the backend)
cd frontend
npm install
npm run dev
```

To serve the built frontend from the backend (same as production):

```powershell
cd frontend; npm run build
# copy frontend/dist to backend/static, or set STATIC_DIR to the dist path
```

## Checks

```powershell
cd backend;  uv run ruff check .; uv run ruff format --check .; uv run mypy; uv run pytest
cd frontend; npm run lint; npm test; npm run build
```

Database tests need no Docker: without `TEST_DATABASE_URL` they start a throwaway local
Postgres through the `pgserver` dev dependency. CI sets `TEST_DATABASE_URL` to a Postgres
service container.

CI runs all of these on every push to `dev`, then builds the Docker image and smoke-tests it.

New migration after changing `app/db/models.py`:

```powershell
cd backend; uv run alembic revision --autogenerate -m "describe the change"
```

Review the generated file, and add RLS policy and `app_tenant` grants for any new user-owned
table (see the initial migration).

## Limits, headers and logs

- **Rate limits (per signed-in user, in memory, so single instance only):** 30 uploads per
  hour (`RATE_LIMIT_UPLOADS_PER_HOUR`), 20 re-analyses per hour
  (`RATE_LIMIT_REANALYZE_PER_HOUR`), 10 chat questions per minute
  (`RATE_LIMIT_CHATS_PER_MINUTE`). Over the limit the API answers `429` with `Retry-After`
  and "Try again in N seconds". `0` turns a limit off. They protect the shared Groq quota.
- **Security headers on every response:** a strict Content-Security-Policy (own scripts and
  styles only, images from itself and Google profile pictures, no framing), `nosniff`,
  `Referrer-Policy: no-referrer`, a locked-down Permissions-Policy, and HSTS when
  `PUBLIC_BASE_URL` is https. API responses are `Cache-Control: no-store`.
- **Request ids:** every response carries `X-Request-ID`. An unexpected error returns a
  generic 500 with "Reference: <id>"; the full error is in the server log under that id.
- **Logs never hold user content:** the request log (`app.access`) records method, path,
  status, time and id, never the query string (search terms, one-time sign-in codes).
  uvicorn's own access log prints full URLs, so run with `--no-access-log` (the Dockerfile
  does) and the app also switches it off. Database errors hide the values being written.
  Application logs carry user and document ids, never document or chat text.

## AI analysis

Analysis runs in the app process: a queue with `ANALYSIS_CONCURRENCY` workers (default 2)
calls a Google ADK agent backed by Groq through ADK's LiteLLM connector. Set
`GROQ_API_KEY` to turn it on. Each document goes `pending`, `analyzing`, then `ready` or
`failed` with a reason the user can read. Rate limits are retried with backoff
(5 s, 20 s, 60 s). Documents left unfinished by a restart are picked up on the next start,
at most 3 tries each.

The model is `GROQ_MODEL` (default `groq/openai/gpt-oss-120b`). Groq retires models, so if
analysis fails with a "model does not exist" error in the logs, pick another from
`GET https://api.groq.com/openai/v1/models`.

**Groq free-tier limits are tight.** On the free tier, `openai/gpt-oss-120b` allows 100 requests
per day, and `openai/gpt-oss-20b` allows 10 requests and 8,000 tokens per minute. Each
analysis uses 1 request for a short document and many for a long one, and a chat question
that searches a long document makes several. When a limit is hit, analysis ends as Failed
("busy", with Re-analyze) and chat answers 503 "busy". Retries wait a few seconds, which
covers per-minute limits but not the daily one. For real use, upgrade the Groq tier.

Tests never call Groq: they use a fake model, and the test setup removes `GROQ_*` variables
from the environment.

## Deploying to Railway

1. Create a Railway project and add the **PostgreSQL** plugin.
2. Add a service from this GitHub repo, tracking the **`dev`** branch. Railway picks up
   `railway.toml` and builds the `Dockerfile`.
3. In the service's variables, set `DATABASE_URL` to reference the Postgres plugin's
   `DATABASE_URL`, plus `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `SESSION_SECRET`,
   `PUBLIC_BASE_URL` (your Railway https URL) and `GROQ_API_KEY`. See `backend/.env.example`.
   Keep the service at **one replica**: the analysis queue lives in the process.
4. Migrations run automatically: `railway.toml` runs `alembic upgrade head` as the
   pre-deploy command, so a failed migration stops the deploy.
5. Generate a public domain. Railway's healthcheck waits for `/api/health` to return 200,
   which requires the database to be reachable.

## API

| Method | Path | Description |
|---|---|---|
| GET | `/api/health` | `200 {"status":"ok","database":"ok"\|"not_configured"}`, or `503` if the database is unreachable |
| GET | `/api/auth/google/login` | Starts Google sign-in (redirect) |
| GET | `/api/auth/google/callback` | Google redirects here; sets the session cookie, redirects to `/` |
| POST | `/api/auth/logout` | Clears the session (`204`) |
| GET | `/api/me` | Current user `{id, email, name, avatar_url}` or `401` |
| POST | `/api/documents` | Upload one file (multipart field `file`). `201` with the document; `400`/`413`/`415` with a reason; `409` at the per-user limit |
| GET | `/api/documents?q=&tag=&doc_type=&status=&sort=&page=&page_size=` | Your documents, newest first (`page_size` up to 50), each with `chat_message_count` and `last_chat_at`; `sort=recent_chat` puts the most recently chatted first. With `q` (up to 200 characters): best match first unless `sort=newest`, and each content match carries `snippet`, a list of `{text, match}` parts |
| GET | `/api/facets` | Your tags and document types with counts, for the filters |
| GET | `/api/documents/{id}` | One document with its analysis (`null` until ready) |
| GET | `/api/documents/{id}/chat` | The conversation for that document, oldest first |
| POST | `/api/documents/{id}/chat` | Ask a question (`{"message": "..."}`, up to 2000 characters). Returns `question` and `answer`. `409` when the file had no text, `503` when the AI is busy or `GROQ_API_KEY` is missing, `502` when it fails |
| DELETE | `/api/documents/{id}/chat` | Clear the conversation (`204`) |
| GET | `/api/chats/recent?limit=` | Your latest conversations (default 5, up to 20), with the last question |
| POST | `/api/documents/{id}/reanalyze` | Analyze again (`202`); `409` while in progress or when the file had no text; `503` without `GROQ_API_KEY` |
| GET | `/api/documents/{id}/text` | Its extracted text |
| DELETE | `/api/documents/{id}` | Delete it with its chunks, analysis and chat (`204`) |
| GET | `/api/docs` | OpenAPI docs (disabled when `APP_ENV=production`) |

Another user's document id returns `404`, exactly like an id that never existed.

All non-GET `/api` requests must send `X-Requested-With: fetch` (CSRF defence), else `403`.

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

- Milestone 9 (deployment): running on Railway in a `dev` environment (US East), with
  Postgres, Google sign-in and Groq. See "Deploying to Railway" for the exact setup.

## Google sign-in setup

1. In Google Cloud, use a **project of its own** for this app. The OAuth consent screen is
   shared by every client in a project, so reusing a project that already has other OAuth
   clients means editing something they depend on.
2. **Google Auth Platform**: set up the consent screen. App name, your email as support and
   notification contact, audience **External** (a project with no organisation cannot use
   Internal). It starts in **Testing** mode.
3. **Audience, Test users**: add every Google account that may sign in (up to 100). In
   Testing mode anyone else gets "Access blocked". To let anyone sign in, publish the app to
   Production; the basic scopes (`openid`, `email`, `profile`) need no Google review.
4. **Clients, Create client**, type **Web application**. Add only **Authorized redirect URIs**
   (the sign-in runs on the server, so no JavaScript origins), one per place you sign in from:
   - `http://localhost:5173/api/auth/google/callback` (Vite dev server)
   - `http://localhost:8000/api/auth/google/callback` (backend serving the built app)
   - `https://<your-app>.up.railway.app/api/auth/google/callback` (Railway)
5. Google shows the **client secret once**, when the client is created. Copy it straight into
   `backend/.env` and/or Railway; if you miss it, add a new secret on the client page.
6. `PUBLIC_BASE_URL` must be the origin you browse from; the redirect URI is built from it.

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
railway.toml  Reference copy of the Railway build/deploy settings (set the same values in the dashboard, see below)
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

This is the setup that is running now: one Railway project, one environment named `dev`
tracking the `dev` branch, a web service and a Postgres database, both in US East
(Virginia). Order matters, because Google needs the Railway address and the app needs
Google's client.

**Important:** Railway's service settings page states that, since 2026-08-28, services that
never used a config file cannot adopt one. So the build and deploy settings below are made in
the dashboard rather than relying on `railway.toml`, which is kept as a record of the intended
values (it was not verified whether Railway also reads it). Without the pre-deploy migration
the app starts with an empty database and every request fails.

1. **Project and database.** Create a Railway project, rename its environment to `dev`, and
   add **PostgreSQL**. Railway picks a default region (it chose EU West here). Open the
   service's *Settings, Regions & Replicas*, choose **US East (Virginia)**, and deploy before
   the database holds anything, because moving a volume later causes downtime.
2. **GitHub access.** Install Railway's GitHub App on the account that owns the repo, limited
   to this one repository. It asks for read and write access to code, actions, deployments
   and more on that repo.
3. **Web service.** Add a service from the GitHub repo, branch **`dev`**. Before the first
   deploy, set in the service's *Settings*:
   - Builder: **Dockerfile** (path `/Dockerfile`).
   - Region: **US East (Virginia)**, 1 replica. Keep it at **one replica**: the analysis
     queue and rate limits live in the process.
   - Pre-deploy command: `alembic upgrade head` (timeout 300 s), so a failed migration stops
     the deploy.
   - Healthcheck path: `/api/health` (timeout 300 s).
   - Watch paths: `/**` and `!README.md`, so every push deploys except one that only
     changes the README.
   - Public networking: **Generate Domain**. The name only appears after the first deploy.
4. **Variables** (service *Variables* tab). Add them one at a time in the form rather than the
   raw editor, which can mangle `${{ }}` references:
   - `APP_ENV` = `production` (also hides the API docs page)
   - `DATABASE_URL` = `${{Postgres.DATABASE_URL}}` (a reference, so the password is never
     copied around)
   - `PUBLIC_BASE_URL` = `https://${{RAILWAY_PUBLIC_DOMAIN}}`
   - `SESSION_SECRET` = `${{secret(64)}}` (Railway generates it; never type one)
   - `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GROQ_API_KEY` (see below)
5. **Google.** Do "Google sign-in setup" above using the Railway address as the redirect URI,
   then add `GOOGLE_CLIENT_ID` (public) and `GOOGLE_CLIENT_SECRET`.
6. **Groq.** Create a key at console.groq.com/keys, ideally one just for this environment so
   it can be revoked on its own. Add it as `GROQ_API_KEY`.
7. **Seal the secrets** (variable's ⋮ menu, *Seal*): `SESSION_SECRET`, `GOOGLE_CLIENT_SECRET`,
   `GROQ_API_KEY`. A sealed value is hidden from the dashboard and the API for good; the app
   can still read it. Two cautions: a sealed variable cannot be renamed, only deleted and
   re-added (a mistyped name like `GROQA_API_KEY` means the app silently runs without AI),
   and Railway's *staged changes* review panel prints variable values in clear text, so do
   not open it, or screen-share it, once secrets are in.
8. **Deploy**, then check: `/api/health` returns `{"status":"ok","database":"ok"}`, the
   deploy logs show no "sign-in disabled" or "AI disabled" warning, and signing in works.

**Check isolation after every setup.** Sign in with two Google accounts (one in a private
window), upload a different file in each, and confirm neither sees the other's files, search
results or chats, and that opening one account's document link as the other shows
"Document not found".

**Plan limits to know about.** The Trial plan caps a service at 2 vCPU and 1 GB and comes with
a small credit (about $5 or 30 days). More CPU and memory, such as 4 vCPU and 4 GB, needs a
paid plan (*Replica Limits* in the service's Settings). Groq's free tier is also small (see
"AI analysis"), so busy messages are expected under real use.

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

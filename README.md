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

Milestone 1 (skeleton) — health endpoint, SPA serving, Docker image, CI.
Auth, uploads, analysis, search and chat come in later milestones.

## Layout

```
backend/    FastAPI app (app/), tests (tests/), uv project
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
# 1. Database (optional in milestone 1)
docker compose up -d

# 2. Backend on http://localhost:8000
cd backend
copy .env.example .env
uv sync
uv run uvicorn app.main:app --reload --port 8000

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

CI runs all of these on every push to `dev`, then builds the Docker image and smoke-tests it.

## Deploying to Railway

1. Create a Railway project and add the **PostgreSQL** plugin.
2. Add a service from this GitHub repo, tracking the **`dev`** branch. Railway picks up
   `railway.toml` and builds the `Dockerfile`.
3. In the service's variables, set `DATABASE_URL` to reference the Postgres plugin's
   `DATABASE_URL`. More variables are added in later milestones (see `backend/.env.example`).
4. Generate a public domain. Railway's healthcheck waits for `/api/health` to return 200,
   which requires the database to be reachable.

## API

| Method | Path | Description |
|---|---|---|
| GET | `/api/health` | `200 {"status":"ok","database":"ok"\|"not_configured"}`, or `503` if the database is unreachable |
| GET | `/api/docs` | OpenAPI docs (disabled when `APP_ENV=production`) |

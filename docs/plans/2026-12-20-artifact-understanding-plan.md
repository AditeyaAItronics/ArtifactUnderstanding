# ArtifactUnderstanding — Design & Implementation Plan

- **Date:** 2026-12-20
- **Branch:** `dev` (the only working branch — no feature branches)
- **Status:** In progress — milestones 1 (skeleton), 2 (database and tenancy), 3 (Google sign-in), 4 (upload and extraction), 5 (analysis), 6 (search), 7 (chat) and 8 (hardening) done

---

## 1. Goal

A multi-tenant web application where each signed-in user uploads **documents**, gets an
automatic **AI analysis** of each one, can **chat with a document**, and can **search their
own library**. Every user is their own tenant: **no user can ever see, search, chat with, or
infer the existence of another user's data.**

### In scope (v1)

- Sign in with Google (only login method)
- Upload documents: PDF, DOCX, TXT, Markdown (size-capped)
- Text extraction; original file discarded after extraction
- Automatic analysis on upload: summary, key points, tags, document type
- Chat with a single document, history saved per document
- Library search: full-text over filename / content / tags, plus filters
- Delete a document (and its analysis + chat history)
- Deployed on Railway: one app service + one Postgres database

### Out of scope (v1) — candidates for phase 2

- Chat across the whole library (needs embeddings + pgvector; Groq has no embedding API)
- Storing / downloading original files (would need object storage, e.g. R2/S3)
- Images, scanned PDFs (OCR), code, spreadsheets
- Organizations / teams / sharing between users
- Email-password login, MFA, account deletion self-service UI (admin script only in v1)
- Billing, quotas beyond simple per-user limits

---

## 2. Decisions recap

| Area | Decision |
|---|---|
| Tenancy | One user = one tenant; strict per-user isolation |
| Auth | Google OAuth (authorization-code + PKCE), server-side; our own session cookie |
| Frontend | React + TypeScript (Vite), served by the backend from the same origin |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async) + Alembic |
| AI | Google ADK 2.x (`google-adk>=2.6,<3`) with Groq via ADK's LiteLLM connector (`groq/openai/gpt-oss-120b` by default, configurable; see 9.3) |
| Database | Railway Postgres; Row-Level Security as a backstop to app-level scoping |
| File storage | Extracted text only, stored in Postgres |
| Deployment | Single Railway service built from a multi-stage Dockerfile + Railway Postgres |

---

## 3. Architecture

```
Browser (React SPA)
   │  same origin, HttpOnly session cookie
   ▼
Railway service: FastAPI (uvicorn)
   ├── /api/auth/*      Google OAuth, session, logout
   ├── /api/documents*  upload, list/search, detail, delete
   ├── /api/documents/{id}/chat   chat with one document
   ├── /api/health      liveness/readiness
   ├── /*               built React static files (SPA fallback to index.html)
   │
   ├── Ingestion: validate → extract text → store → enqueue analysis
   ├── Analysis worker (in-process background task) → ADK analysis agent → Groq
   └── Chat → ADK chat agent (+ scoped tools) → Groq
   │
   ▼
Railway Postgres (RLS enforced on all user-owned tables)
```

**Why one service:** same-origin means no CORS and a first-party `SameSite=Lax` cookie, which
is the simplest and safest setup for OAuth sessions. Splitting frontend/backend later is easy.

---

## 4. Repository layout (target)

```
/
├── backend/
│   ├── app/
│   │   ├── main.py            FastAPI app factory, static file mounting, routers
│   │   ├── config.py          settings from env vars (pydantic-settings)
│   │   ├── db/                engine, session, per-request tenant context, models
│   │   ├── auth/              Google OAuth, session cookie, current-user dependency
│   │   ├── documents/         routes, repository, extraction, search
│   │   ├── analysis/          ADK analysis agent, worker, prompts, schemas
│   │   ├── chat/              ADK chat agent, tools, routes, history repository
│   │   └── security/          CSRF check, rate limiting, upload validation
│   ├── migrations/            Alembic
│   ├── tests/
│   └── pyproject.toml
├── frontend/
│   ├── src/
│   │   ├── api/               typed API client
│   │   ├── pages/             Login, Library, DocumentDetail, NotFound
│   │   ├── components/        UploadDropzone, DocumentList, AnalysisPanel, ChatPanel, SearchBar
│   │   └── hooks/
│   ├── package.json
│   └── vite.config.ts
├── Dockerfile                 multi-stage: build frontend → python runtime with static files
├── railway.toml               build + deploy config, healthcheck
├── docker-compose.yml         local Postgres for development
├── .env.example
├── docs/plans/                this document
└── README.md                  setup, local dev, deploy instructions
```

---

## 5. Data model

All primary keys are UUIDs. All timestamps are `timestamptz`.

| Table | Columns | Notes |
|---|---|---|
| `users` | `id`, `google_sub` (unique), `email`, `name`, `avatar_url`, `created_at`, `last_login_at` | The tenant. Not RLS-filtered for login lookup; only touched by the auth module. |
| `documents` | `id`, `user_id` → users (cascade), `filename`, `mime_type`, `size_bytes`, `char_count`, `text`, `search_vector` (tsvector generated from filename only, GIN index; content is searched through `document_chunks`), `status` (`pending` / `analyzing` / `ready` / `failed`), `error`, `attempts`, `created_at`, `updated_at` | Index on `(user_id, created_at desc)`. |
| `analyses` | `document_id` (PK, → documents cascade), `user_id`, `summary`, `key_points` (jsonb array of strings), `tags` (text[], GIN index), `doc_type`, `model`, `created_at` | `user_id` duplicated so RLS needs no join. |
| `document_chunks` | `id`, `document_id` (→ documents cascade), `user_id`, `ordinal`, `content`, `search_vector` (tsvector, GIN index) | Paragraph-boundary chunks (~2k chars, small overlap) written at extraction time. Used by map-reduce analysis and the chat agent's in-document search. |
| `chat_messages` | `id`, `document_id` (→ documents cascade), `user_id`, `role` (`user` / `assistant`), `content`, `created_at` | Indexes on `(document_id, created_at)` (history, per-document counts) and `(user_id, created_at desc)` (recent chats across the library). |

Chat activity for the library (message count, last chat time) is computed from
`chat_messages` with an aggregate per page of documents, not stored on `documents`, so it can
never drift out of sync. Revisit with a denormalized column only if it shows up as slow.

### Change from the earlier sketch: chat history in our own table

Earlier we considered ADK's `DatabaseSessionService` for chat history. ADK manages its own
tables and its own DB connections, so they **would not be covered by our RLS policies**.
Because isolation is a hard requirement, chat history lives in our own RLS-protected
`chat_messages` table. For each chat turn we build a short-lived ADK session in memory
(`InMemorySessionService`), seed it with the recent history from `chat_messages`, run the
agent, then persist the new user and assistant messages. Nothing user-owned lives outside
RLS-protected tables.

### Row-Level Security design

- A migration creates a `NOLOGIN` role `app_tenant` with only `SELECT/INSERT/UPDATE/DELETE`
  on `documents`, `analyses`, `document_chunks`, `chat_messages`.
- RLS is `ENABLE`d (not `FORCE`d) on those four tables. Policy on each:
  `user_id = current_setting('app.user_id')::uuid` for `USING` and `WITH CHECK`.
  Not forcing is deliberate: the owner login (a superuser on Railway, which bypasses RLS
  anyway) stays unrestricted for sign-in and the startup recovery job. `app_tenant` is neither
  owner nor superuser, so RLS always applies to it. *(Changed in milestone 2.)*
- Child tables (`analyses`, `document_chunks`, `chat_messages`) reference documents through a
  composite foreign key `(document_id, user_id) → documents(id, user_id)`. Foreign-key checks
  bypass RLS, so without this a tenant could attach a row to another user's document by id;
  with it, the child's owner must equal the document's owner. *(Added in milestone 2.)*
- Railway's `DATABASE_URL` connects as a superuser-like owner, and **superusers bypass RLS**.
  So every tenant-scoped transaction begins with `SET LOCAL ROLE app_tenant` and
  `SET LOCAL app.user_id = '<uuid>'`. `SET LOCAL` resets at transaction end, so pooled
  connections never leak a previous user's context.
- If `app.user_id` is unset, `current_setting` fails → query errors instead of returning data
  (fail closed). Use `current_setting('app.user_id', true)` only where a NULL-safe compare
  deliberately yields zero rows.
- The auth module (user lookup/creation) and migrations run without the tenant role.
- The background analysis worker also opens tenant-scoped transactions using the document
  owner's `user_id`.

---

## 6. Authentication

**Google Cloud setup (manual, once):** create an OAuth 2.0 Client (Web application) with
authorized redirect URIs `https://<railway-domain>/api/auth/google/callback` and
`http://localhost:8000/api/auth/google/callback`. Scopes: `openid email profile`.

**Flow:**
1. `GET /api/auth/google/login` — generate `state` and PKCE verifier; store both in a
   short-lived (10 min) signed HttpOnly cookie; redirect to Google.
2. `GET /api/auth/google/callback` — verify `state` matches; exchange code (with PKCE
   verifier); verify ID token signature, issuer, audience = our client id, expiry, and
   `email_verified`; upsert user by `google_sub`; set session cookie; redirect to `/`.
3. Session cookie: signed (itsdangerous or equivalent), contains user id + issued-at,
   HttpOnly, `Secure` (in production), `SameSite=Lax`, 7-day max age, rolling refresh.
   No Google access/refresh tokens are stored.
4. `GET /api/me` — current user or 401.
5. `POST /api/auth/logout` — clears cookie.

**CSRF:** `SameSite=Lax` plus a required `X-Requested-With: fetch` header on all
non-GET `/api` requests (browsers cannot set it cross-site without CORS preflight, which we
never allow).


**As built (milestone 3):**
- The login cookie also carries an OIDC `nonce`, checked against the ID token, and is
  single-use: the callback always deletes it.
- Cookies use the `__Host-` prefix and `Secure` when `PUBLIC_BASE_URL` is https.
- Sessions are stateless and signed (itsdangerous, separate salts for session and login
  cookies); each request also checks the user still exists. Refreshed once a day old.
  Known limit: a stolen session cookie stays valid until it expires (7 days), because there
  is no server-side session list. Add a per-user session version if revocation is needed.
- ID tokens are verified with PyJWT against Google's JWKS (RS256 only, audience, issuer,
  expiry with 60 s leeway, nonce, `email_verified`).
- Sign-in is disabled (503) rather than crashing when Google settings or a 32+ character
  `SESSION_SECRET` are missing.
- Local development signs in through the Vite dev server (`PUBLIC_BASE_URL=http://localhost:5173`),
  whose proxy keeps the callback and cookies on one origin.
---

## 7. HTTP API

All under `/api`, JSON, session required unless noted. A resource owned by another user (or
non-existent) returns **404**, never 403.

| Method & path | Purpose |
|---|---|
| `GET /health` | No auth. Returns ok + DB reachability. Used by Railway healthcheck. |
| `GET /auth/google/login`, `GET /auth/google/callback`, `POST /auth/logout`, `GET /me` | See §6. |
| `POST /documents` | Multipart upload (one file). Validates, extracts, stores, enqueues analysis. Returns document with `status: pending`. |
| `GET /documents` | List/search. Query params: `q` (full text), `tag`, `doc_type`, `status`, `sort` (`newest` default, `recent_chat`, or `relevance` when `q` is set), `page`, `page_size` (max 50). Returns items with title, status, tags, doc_type, snippet (when `q`), created_at, `chat_message_count`, `last_chat_at` (null if never chatted). `recent_chat` puts documents with chats first, most recent chat first, then the rest newest first. |
| `GET /chats/recent` | The current user's most recently active document chats (default 5, max 20): document id, filename, `last_chat_at`, `chat_message_count`, and the first ~120 characters of the last user question. Powers the library's "Recent chats" panel. |
| `GET /documents/{id}` | Document metadata + analysis (if ready) + text preview length info. |
| `GET /documents/{id}/text` | Full extracted text (for the viewer pane). |
| `POST /documents/{id}/reanalyze` | Re-run analysis (allowed when `failed` or `ready`). |
| `DELETE /documents/{id}` | Deletes document, analysis, chat history (cascade). |
| `GET /documents/{id}/chat` | Chat history for the document. |
| `POST /documents/{id}/chat` | Send a message; returns assistant reply. Streaming (SSE) is a stretch goal; v1 returns the full reply. |
| `DELETE /documents/{id}/chat` | Clear chat history for the document. |
| `GET /tags` | The current user's distinct tags with counts (for filter UI). |

Error shape: `{ "error": { "code": "...", "message": "..." } }` with appropriate status.

---

## 8. Document ingestion

1. **Validate:** extension and sniffed MIME must agree and be one of PDF / DOCX / TXT / MD;
   size ≤ `MAX_UPLOAD_MB` (default 10 MB); reject encrypted PDFs; per-user cap on document
   count (default 200) and on uploads per hour (default 30).
2. **Extract text:**
   - PDF → `pypdf` (text layer only; if extracted text is near-empty, mark `failed` with
     "No selectable text — scanned PDFs are not supported yet").
   - DOCX → `python-docx` (paragraphs + tables).
   - TXT / MD → decode as UTF-8 with fallback detection (`charset-normalizer`).
   - Normalize whitespace; enforce a max extracted length (default 1,000,000 chars).
3. **Store** the document row (`status = pending`) and its chunks in one transaction; discard the uploaded bytes.
4. **Enqueue** analysis as an in-process background task (bounded `asyncio` worker pool,
   concurrency default 2 to respect Groq rate limits).
5. **Startup recovery:** on boot, any document left `pending` or `analyzing` (e.g. after a
   Railway redeploy) is re-queued. `attempts` caps retries at 3 → then `failed`.

A separate job queue (Redis, Celery) is deliberately not used in v1; the in-process worker
plus startup recovery is sufficient at this scale and keeps Railway to two components.


**As built (milestone 4):**
- Type check: extension picks the parser, and content must match (`%PDF-` header; a zip
  containing `word/document.xml`; no NUL bytes in text). A renamed file gets `415`.
- PDFs encrypted with an open password are rejected; PDFs with only an owner password
  (restrictions, no open password) are read. Over 2,000 pages is rejected.
- Word files over 50 MB unpacked or 5,000 zip entries are rejected (zip-bomb guard).
- Text encoding: UTF-8 or BOM first; then Windows-1252 when the result plainly reads as
  Western European text; otherwise statistical detection. Detection alone garbled short
  French text into a Central European code page, which this rule fixes.
- Files with no usable text (scanned PDFs, empty files) are saved as `failed` with a reason,
  so they show in the library, rather than being rejected.
- Text over `MAX_DOCUMENT_CHARS` is rejected, not truncated, so analysis never silently
  covers only part of a document.
- Chunks: paragraphs packed to about 2,000 characters, long paragraphs split between words,
  each chunk prefixed with about 200 characters from the previous one.
- Extraction runs in a worker thread with a 60-second limit.
- Known limit: the whole upload is received before the size check; a body far over the
  limit is still spooled to a temp file first. Railway's own request limits apply in front.
  Upload rate limiting is deferred to milestone 8 as planned.
---

## 9. AI agents (Google ADK 2.x + Groq)

**Model wiring:** ADK `LiteLlm` model wrapper with model string from `GROQ_MODEL`
(default `groq/openai/gpt-oss-120b`); `GROQ_API_KEY` from environment. Verify at
implementation time the exact ADK 2.x import paths and runner API against the installed
version, and that the chosen Groq model is still offered.

### 9.1 Analysis agent

- ADK `LlmAgent` with a strict output schema: `summary` (≤ ~200 words), `key_points`
  (3–10 strings), `tags` (3–8 lowercase short strings), `doc_type` (one of a fixed list:
  report, article, contract, invoice, resume, manual, notes, email, research paper,
  presentation text, other).
- **Long documents:** Groq context windows and rate limits mean we cannot always send the
  full text. Strategy: if text fits a configurable budget (default ~60k chars), single pass.
  Otherwise **map-reduce**: split into overlapping chunks on paragraph boundaries, summarize
  each chunk (map), then run the analysis agent over the chunk summaries (reduce).
- Run with an ephemeral in-memory ADK session — nothing persisted by ADK.
- Validate the JSON result; on schema failure retry once with a repair instruction; then
  mark `failed` with a readable error. Transient Groq errors (429/5xx) retry with backoff.
- Write `analyses` row and set `status = ready` in one tenant-scoped transaction.

### 9.3 As built (milestone 5)

- **Model:** `llama-3.3-70b-versatile` is no longer offered by Groq (checked against the
  models API on 2026-12-21). Default is now `groq/openai/gpt-oss-120b` (131k context).
  `GROQ_MODEL` stays configurable because Groq retires models.
- **Text budget:** 24,000 characters per call (about 6k tokens), not the ~60k first planned,
  so a single call fits Groq's free-tier tokens-per-minute limit. Configurable with
  `ANALYSIS_TEXT_BUDGET_CHARS`. Map-reduce repeats until the section summaries fit.
- **No ADK output schema:** the agent is asked for JSON and the result is parsed and
  normalized in our code (JSON found inside chatter or code fences, tags lowercased and
  de-duplicated, unknown types become `other`, lists capped), with one repair retry. This
  works with any Groq model, including ones without JSON mode.
- **Instruction passed as a function:** ADK fills `{placeholders}` in string instructions
  from session state, which would break the JSON example in the prompt.
- **Prompt injection:** document text is wrapped in `<document>` tags, a closing tag inside
  the text is neutralized, and the instruction says never to follow instructions in it. A
  live test with "Ignore all previous instructions..." inside a contract was ignored.
- **Errors:** ADK reports provider errors as events (exception class name in `error_code`);
  these are mapped to retryable (rate limit, timeout, 5xx) or permanent. Users see one of
  three fixed messages; provider details go to logs only, by exception type.
- **Worker:** `asyncio` queue, 2 tasks. Claim (`SELECT ... FOR UPDATE`, attempts+1) and save
  are separate tenant transactions with the model call between them, so no transaction
  stays open for minutes. Save is skipped if the document was deleted meanwhile. Duplicate
  queue entries are ignored. Startup recovery uses the owner role to find unfinished
  documents across users; each job then runs as its owner.
- **Re-analyze** drops the old analysis and resets attempts. Refused (409) while in
  progress or when the upload had no text; 503 when no key is set.
- **List responses** no longer load document text; they carry `tags` and `doc_type` from
  the analysis.
- **Known limits:** in-process queue means one replica only; a restart mid-analysis
  re-runs that document (counted against its 3 tries).

### 9.2 Chat agent

(Design below; what was actually built is in 9.4.)

- ADK `LlmAgent` instructed to answer **only from the given document**, cite short quotes,
  and say so when the answer isn't in the document.
- **Context:** for documents within the text budget, include the full text in the system
  context. For longer documents, give the agent a tool `search_in_document(query)` that runs
  Postgres full-text search over that document's paragraphs/chunks and returns the top
  passages, plus the stored analysis summary as orientation.
- **Tool scoping (critical):** tools never accept a document id or user id from the model.
  The document id and user id are placed in the ADK session state by our server before the
  run; tools read them from the tool context and query through the tenant-scoped repository.
  A model (or prompt injection inside a document) therefore cannot reach any other document.
- **History:** last N turns (default 20) loaded from `chat_messages`, seeded into an
  in-memory ADK session; new user + assistant messages persisted after the run.
- **Prompt injection posture:** document text is wrapped and labeled as untrusted data in the
  prompt; the agent has no tools with side effects (read-only, single-document scope).

### 9.4 As built (milestone 7)

- **Model wrapper:** `AdkGenerator.converse` runs an ADK agent with the earlier turns
  replayed as events in a throwaway in-memory session, plus optional tools. Analysis and
  chat share one wrapper and one Groq client.
- **Context:** a document within the text budget (24,000 characters) goes into the
  instruction in full, wrapped as untrusted data. A longer one gets its stored summary for
  orientation and the `search_in_document` tool.
- **Tool scoping:** the tool is built per request with the user and document ids bound on
  the server; the model passes only a query. It matches any of the query's words (OR),
  ranked, returns up to 5 passages, and reads through a tenant session with explicit
  `user_id` and `document_id` filters. Test: a query for another user's secret finds nothing.
- **History:** the last 20 messages (`CHAT_HISTORY_MESSAGES`) are sent with each question.
  The question and answer are stored together, in one transaction, only after a successful
  answer; failed turns store nothing and the browser keeps the typed text. If the document
  is deleted while the model is answering, nothing is stored. Answers are capped at 20,000
  characters.
- **Errors:** busy or rate-limited gives 503 after retries (3 s, then 8 s), any other model
  failure gives 502; both use fixed messages and log only the exception type.
- **Chat works without analysis:** it needs only the extracted text, so a document whose
  analysis failed can still be discussed. Files with no text get 409.
- **Library:** rows show message count and last chat time linking to the chat; "Recently
  chatted" sort (`sort=recent_chat`: chatted documents first, then the rest newest first);
  Recent chats panel (`GET /chats/recent`), hidden until there is a chat and while a
  search or filter is active.
- **Frontend:** chat beside the analysis on wide screens, stacked on narrow ones. Messages
  render as text; only `**bold**` is styled, as elements, never as HTML.
- **Isolation:** with the chat module's own `user_id` filters removed, Row-Level Security
  alone kept the isolation tests green. With RLS removed too, 1 of 3 failed, because chat
  routes also check ownership through the documents repository (a further layer).
- **Live finding:** Groq's free tier is tight (see README): 100 requests per day on
  `gpt-oss-120b`; 10 requests and 8,000 tokens per minute on `gpt-oss-20b`. A daily cap
  shows up as "busy". Real use needs a paid tier.
- **Not done:** streaming replies (answers arrive whole), and per-user chat rate limits
  (milestone 8).

---

## 10. Search

- Postgres full-text search in two parts: `documents.search_vector` covers the filename
  (weight A), and `document_chunks.search_vector` covers content; a document's content rank is
  its best-matching chunk, which also gives the snippet. One tsvector over a whole document
  could exceed Postgres's 1 MB tsvector limit for large files, so content is not indexed on
  `documents` itself. *(Changed in milestone 2.)* Tags filtered via array containment. Query parsed with `websearch_to_tsquery('english', q)`
  so users can type natural queries, quotes, and `-exclusions`.
- Ranking with `ts_rank_cd`; snippets via `ts_headline` (limited fragment length).
- Always scoped by RLS + explicit `user_id` filter. Pagination by page/page_size.
- Empty `q` → list newest first with filters applied.

**As built (milestone 6):**
- Search lives in `GET /documents` (`q`, `tag`, `doc_type`, `status`, `sort`). Score =
  best chunk's `ts_rank_cd` + filename `ts_rank_cd` (weight A) + a small bonus when the
  filename contains the query as plain text. The substring match makes partial names work
  ("q4-rep"), which full-text search alone does not.
- Snippets: `ts_headline` on the best chunk, computed only for the rows on the page, with
  control characters as highlight markers (they can't occur in stored text). The API
  returns `{text, match}` parts and the frontend renders `<mark>` from them, so no HTML
  from document content ever reaches the page.
- `GET /facets` replaces the planned `GET /tags`: tags and document types with counts in
  one call.
- Queries made only of stop words, or of punctuation, return no results rather than an
  error. `q` is capped at 200 characters, tags and types at 40.
- Search and filters are kept in the page address (`?q=&tag=&type=&sort=`).
- Isolation: with the app-level `user_id` filters removed, RLS alone still kept the
  isolation tests green; with RLS also off, they failed.
- Not done: prefix matching inside words ("contr" finds `contract.pdf` only by filename),
  and `recent_chat` sort, which comes with chat in milestone 7.

---

## 11. Frontend (React + TypeScript)

- **Tooling:** Vite, React Router, TanStack Query for server state, a small typed fetch
  client that always sends `credentials: 'same-origin'` and `X-Requested-With`.
  Styling: Tailwind CSS (or plain CSS modules — choose at implementation; keep it minimal).
- **Pages:**
  - **Login** — product blurb + "Sign in with Google" button (full-page navigation to
    `/api/auth/google/login`).
  - **Library** — upload dropzone (drag-and-drop + file picker, shows per-file progress and
    validation errors), search bar, tag and type filters, sort (Newest / Recently chatted),
    document list with status badges. Each row with a chat shows a chat icon, message count
    and "Last chat 2 days ago"; clicking that opens the document straight on its chat.
    A "Recent chats" panel lists the last 5 conversations (document name, start of the last
    question, when) for one-click return; hidden until the user has chatted at least once.
    Polls documents in `pending`/`analyzing` until they settle.
  - **Document detail** — left: analysis panel (summary, key points, tags, type, re-analyze);
    right: chat panel (history, input, clear chat). Toggle to view extracted text.
    Delete with confirmation.
  - **Not found** — also used when a document 404s (including other users' ids).
- **Auth handling:** app boot calls `/api/me`; 401 anywhere → route to Login.
- **Dev:** Vite dev server proxies `/api` to `localhost:8000` so cookies stay same-origin.
- **Build:** `vite build` output copied into the backend image and served by FastAPI, with
  SPA fallback for client routes and long-cache headers for hashed assets.

---

## 12. Security checklist

- Tenant isolation: repository layer requires current user; RLS forced; 404 on foreign ids;
  ADK tools take scope only from server-set session state.
- Cookies: HttpOnly, Secure, SameSite=Lax, signed; `SESSION_SECRET` ≥ 32 random bytes.
- CSRF header check on mutating requests; no CORS enabled.
- Upload: type sniffing, size cap, decompression-bomb guard for DOCX (zip size limits),
  encrypted-PDF rejection, extraction timeouts.
- Rate limits: per-user upload and chat limits (in-memory token bucket is acceptable for a
  single instance; note to move to Postgres/Redis if scaled horizontally).
- Security headers: CSP (self only + Google avatar host), `X-Content-Type-Options`,
  `Referrer-Policy`, `frame-ancestors 'none'`.
- Secrets only in Railway variables; `.env` git-ignored; `.env.example` documents names.
- Logs never contain document text, chat content, or tokens; log user ids and document ids only.
- Rendering: AI output rendered as text/Markdown with HTML disabled (no XSS via model output).

### As built (milestone 8)

- **Audit result:** a walk over every route in the app's OpenAPI schema confirms each
  `/api` route outside health and sign-in answers 401 without a session, and every
  per-document route answers a foreign id exactly like a missing one (same status and body).
  A delete removes chunks, analysis and chat. These passed on the existing code; they now
  guard future routes.
- **Rate limits:** in-memory token buckets per user (`app/ratelimit.py`): uploads 30/hour,
  re-analyze 20/hour, chat 10/minute, configurable, `0` = off. A route dependency on top of
  sign-in, so signed-out callers get 401, not 429. Known limit: for uploads the body is read
  before the check runs. Single instance only, like the analysis queue.
- **Headers:** CSP `default-src 'self'` with no `unsafe-inline` (the built app has no inline
  scripts or styles), images also from `https://*.googleusercontent.com`, `frame-ancestors
  'none'`, `object-src 'none'`; plus `nosniff`, `Referrer-Policy: no-referrer`,
  Permissions-Policy, COOP, HSTS only over https. Checked in a browser: an offsite image and
  an inline script were blocked, the Google avatar host was not.
- **Request ids and errors:** our own id per request (a caller-supplied one is ignored, so it
  can't forge log lines); unexpected errors give `{"detail": "Something went wrong.
  Reference: <id>"}` with the traceback only in the log.
- **Logging fixes found while auditing:** (1) application INFO logs never reached the server
  output, because nothing configured Python logging; it is now configured at startup (skipped
  when `APP_ENV=test`). (2) uvicorn's access log wrote full URLs, so search terms and the
  one-time OAuth code; replaced by a path-only request log. (3) SQLAlchemy errors echo the
  parameters being written (document text); the engine now sets `hide_parameters`.
- **Clearer AI-busy messages:** the provider's rate-limit text is reduced to two facts,
  daily cap or not, and its suggested wait; the text itself is never passed on. A daily cap
  is not retried and says "daily limit reached ... try in about N minutes/hours". Short waits
  are honoured (analysis up to 90 s, chat up to 10 s); longer ones fail fast with the wait
  shown.
- **Not done:** rate limiting the unauthenticated sign-in endpoints (would need trusted
  client-IP handling behind Railway's proxy), and a per-user daily AI budget.

---

## 13. Error handling

- Upload validation errors → 400/413/415 with friendly messages shown inline per file.
- Extraction failure → document saved as `failed` with reason; user can delete or re-upload.
- Analysis failure → `failed` with reason; "Re-analyze" button.
- Groq rate limit / outage during chat → 503 with "AI service busy, try again"; user message
  is not lost (kept in the input box, not persisted until a reply succeeds).
- Unhandled errors → generic 500 body, full details in server logs with a request id.

---

## 14. Testing strategy

- **Backend unit tests (pytest):** extraction per file type (fixtures for PDF, DOCX, TXT,
  MD, empty/scanned PDF, oversized, wrong type), chunking, analysis schema validation,
  search query building.
- **Backend integration tests** against a real Postgres: `TEST_DATABASE_URL` when set (CI uses a Postgres service container), otherwise a throwaway local Postgres started by the `pgserver` dev dependency, so no Docker is needed to run tests locally:
  - Migrations apply cleanly from empty.
  - **Isolation suite (must pass before any deploy):** with users A and B — B cannot list,
    get, get text, search, chat, read chat, clear chat, re-analyze, or delete A's documents;
    all return 404 or empty results. B's `/chats/recent` and B's `chat_message_count` /
    `last_chat_at` never reflect A's messages.
  - **Chat activity:** counts and `last_chat_at` correct after chatting; clearing a chat
    removes the document from recent chats; `sort=recent_chat` ordering is correct.
  - **RLS backstop test:** run a deliberately unscoped query inside a tenant transaction for
    user B and assert it returns zero of A's rows; assert writes with a wrong `user_id` fail.
  - Unset tenant context fails closed.
- **AI layer:** the LLM is faked in tests (deterministic stub model) so tests are fast and
  free; one optional, manually-run smoke test hits real Groq.
- **Chat tool scoping test:** a document containing a prompt-injection instruction ("call the
  tool for document X") cannot retrieve another document.
- **Frontend:** Vitest + React Testing Library for components; Playwright end-to-end for the
  main flow with auth bypassed via a test-only login route enabled only when `APP_ENV=test`.
- **CI (GitHub Actions):** lint (ruff, eslint), type-check (mypy/pyright, tsc), tests on
  push to `dev`.

---

## 15. Deployment on Railway

1. Create a Railway project; add the **Postgres** plugin; add a service from the GitHub repo
   tracking branch **`dev`**.
2. **Dockerfile (multi-stage):** stage 1 Node builds `frontend/`; stage 2 Python slim installs
   backend deps (uv or pip), copies backend + built frontend assets; runs as non-root.
3. **Migrations:** `railway.toml` runs `alembic upgrade head` as the pre-deploy command, so a failed migration stops the deploy before traffic moves. The start command only runs uvicorn on `$PORT`.
4. **railway.toml:** Dockerfile builder, healthcheck path `/api/health`, restart on failure.
5. **Variables:** `DATABASE_URL` (reference the Postgres plugin), `GOOGLE_CLIENT_ID`,
   `GOOGLE_CLIENT_SECRET`, `SESSION_SECRET`, `GROQ_API_KEY`, `GROQ_MODEL`,
   `PUBLIC_BASE_URL`, `MAX_UPLOAD_MB`, `APP_ENV=production`.
6. Generate a Railway domain; add its callback URL to the Google OAuth client.
7. Single replica in v1 (in-process worker and in-memory rate limiter assume one instance).
8. Backups: rely on Railway Postgres backups; document restore steps in README.

---

## 16. Implementation milestones

Each milestone ends with tests passing and a working, demoable state on `dev`.

| # | Milestone | Deliverables | Done when |
|---|---|---|---|
| 1 | Skeleton | Repo layout, FastAPI app with `/api/health`, Vite React app, Dockerfile, docker-compose Postgres, `.env.example`, README, CI | `docker build` works; app serves SPA + health locally |
| 2 | Database & tenancy | SQLAlchemy models, Alembic migrations, `app_tenant` role, RLS policies, tenant-scoped session helper | RLS backstop + fail-closed tests pass |
| 3 | Google auth | OAuth login/callback, session cookie, `/api/me`, logout, CSRF check, Login page, auth guard | Can sign in locally with Google and see own name |
| 4 | Upload & extraction | Upload endpoint, validation, extractors, chunking, Library page with dropzone and list | Upload PDF/DOCX/TXT/MD → appears as `pending` with text stored |
| 5 | Analysis | ADK + Groq wiring, analysis agent, map-reduce for long docs, worker pool, startup recovery, analysis panel | Upload → becomes `ready` with summary/key points/tags/type |
| 6 | Search | FTS column + index, list/search endpoint, tag/type filters, `/api/tags`, search UI | Search returns ranked results with snippets, own docs only |
| 7 | Chat | `chat_messages`, chat agent with scoped tools, history, chat panel, clear chat, chat count + last chat on library rows, "Recently chatted" sort, `/api/chats/recent` + Recent chats panel | Multi-turn Q&A grounded in the document; past chats easy to reopen from the library |
| 8 | Isolation & hardening | Full two-user isolation suite, prompt-injection test, rate limits, security headers, logging hygiene | All security tests green |
| 9 | Deploy | Railway project, variables, Google OAuth production redirect, first deploy from `dev`, smoke test | Live URL: two real Google accounts verified isolated |

---

## 17. Risks & open questions

- **Groq context/rate limits:** free/dev tiers have tight tokens-per-minute limits. Mitigated
  by worker concurrency limit, backoff, and map-reduce. May need a paid Groq tier for heavy use.
- **ADK 2.x API churn:** releases are frequent; pin a minor range and verify imports and the
  runner/session APIs at the start of milestone 5.
- **Groq model availability:** model names change; keep `GROQ_MODEL` configurable.
- **Scanned PDFs** produce no text in v1 — surfaced clearly to users; OCR is phase 2.
- **Single instance assumption:** in-process worker + in-memory rate limiting; revisit before
  scaling to multiple replicas (move queue/limits to Postgres or Redis).
- **Open:** UI styling preference (Tailwind vs. minimal CSS)? Desired per-user limits
  (document count, upload size, chat messages/day)? Custom domain now or later?

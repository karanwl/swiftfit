# Architecture

SwiftFit is one program: a Python server that serves both the API and the UI on one local port, with its data in a SQLite file.

It is built so the model work can live outside it. SwiftFit owns the data, the order of the tailoring steps, the checks, the page fitting and the rendering. The writing comes either from the person's own agent, calling SwiftFit's tools over MCP or HTTP, or from a provider SwiftFit calls itself.

```
browser ──► http://localhost:8000 ──► FastAPI (backend/app/main.py)
                                        ├─ /api/*        JSON API
                                        ├─ /mcp, OAuth   assistant connector (MCP agents)
                                        ├─ /api/v1       the same tools over HTTP (API keys)
                                        ├─ /*            the built UI (frontend/out)
                                        └─ in-process worker ──► your AI provider
                                     SQLite: <data folder>/swiftfit.db
```

## Running

- **`backend/app/launcher.py`** is the `swiftfit` command, and what the desktop builds run. It picks the data folder, refuses to start twice, picks a port, sets the public URL, starts uvicorn, opens the browser and shows the tray icon. `swiftfit backup` copies the database with SQLite's backup API.
- **`backend/app/main.py`** builds the FastAPI app. On startup it runs migrations (`app/migrate.py`, one Alembic baseline in `migrations/`), creates the local user, and starts the scheduler and the in-process worker that executes queued tailoring runs.
- **`backend/app/core/static_ui.py`** serves the frontend's static export and adds the security headers. API routes are registered first and keep precedence.

## Local, single user

- **`app/auth.py`**: a request with no credentials is the one local user (`local@localhost`), created on first start. A Bearer token is checked strictly; this is how the assistant connector's tokens are validated.
- **`app/core/local_guard.py`**: refuses requests addressed to non-local hostnames (DNS rebinding, `421`) and cross-site state-changing requests (CSRF, `403`).
- **`app/core/config.py`**: settings from the environment. `ensure_local_secrets()` generates `AUTH_SECRET` and `SECRETS_KEY` into `<data>/secrets.env` on first run.

## Storage

- SQLite by default (`app/db.py`: WAL, a 30 s busy timeout, foreign keys on). PostgreSQL works through `DATABASE_URL`; a few Postgres-only statements are guarded by dialect.
- Models are in `app/models/`, one module per domain; `app/models/tables.py` re-exports them all.
- Schema changes are Alembic migrations. `tests/test_migrations.py` checks that a fresh database built from migrations matches the models.

## AI providers

- **Who does the model work** is the `ai_mode` setting: `agent` or `provider` (`app/services/runtime_config.py`). Connecting an agent sets `agent` when nothing else is set up. In agent mode nothing on the server calls a model; the paths that would (reading pasted resume text, the Tailor button) point to the agent instead.
- **`app/api/ai_settings.py`**: Settings → AI. Stores the chosen provider, its key (encrypted, `app/core/secrets.py`), a local server's address, and a fast and a strong model.
- **`app/services/metering/pricing.py`**: `route_for(task)` decides which provider and model a task uses: a per-task override, then the saved choice, then any configured key with a sensible default model. `ai_ready()` says whether anything is reachable.
- **`app/services/llm.py`**: the provider clients (Anthropic, OpenAI and OpenAI-compatible APIs). `require_ai_ready()` refuses model work up front when nothing is configured, so a run never fails halfway for lack of a key.
- `app/api/admin_panel.py` keeps the detailed per-task routing table for anyone who wants it.

## Tailoring

- **`app/services/applications/tailoring.py`** turns a saved job into a queued run.
- **`app/services/runs/`** is the work queue (`agent_runs` rows), the worker lanes and the scheduler.
- **`app/services/resumes/tailoring/`** is the pipeline: `pipeline.py` is the workflow graph; `stages/` holds the decision stages (job analysis, positioning, evidence, quality checks); `prompts/` the instructions; `rendering/` the document plan, layout fitting, and the PDF and DOCX writers. PDFs are drawn on the server.
- Two modes, described in [tailoring-modes.md](tailoring-modes.md): Strict (the default, with fact checks) and Extended (your own instructions in one call).

## Assistant connector

- **`app/api/assistant_mcp.py`** is the MCP server mounted at `/mcp`. Its tools call the app's own API in-process.
- **`app/api/connect.py`** and **`app/services/integrations/assistant_oauth.py`** implement OAuth with dynamic client registration and the browser consent page (`frontend/app/(session)/connect/assistant`).
- **`app/services/integrations/external_tailoring.py`** runs tailoring where the assistant writes each stage itself.
- **`app/api/agent_api.py`** is the HTTP tool API at `/api/v1`. It runs the MCP server's own registered tools, through the same permission check, as the owner of an API key (`app/services/integrations/agent_api_keys.py`; only key hashes are stored). There is no second implementation of any tool. See [agent-api.md](agent-api.md).
- **`POST /api/workspace/resume/structured`** (`save_structured_resume`) stores a resume the agent has already structured, so getting a resume in needs no server-side model.

## Frontend

- Next.js, built with `output: "export"` into `frontend/out`. No server code; every page is a client component that calls `/api` on the same origin.
- `lib/api.ts` is the fetch wrapper, `lib/session.tsx` reads `/api/auth/me`, and `lib/api-schema.d.ts` is generated from the backend's OpenAPI (`npm run api:types`).
- Pages: `/welcome` (first-run setup), `/applications`, `/tailor`, `/resume-editor/edit`, `/settings`, `/connect`.
- In development, `next dev` forwards API paths to `:8000` (see `next.config.ts`).

## Packaging

- `Dockerfile` and `docker-compose.yml`: one container, the port published on `127.0.0.1`.
- `packaging/swiftfit.spec`: PyInstaller one-folder build containing Python, the app, the UI and the migrations. `.github/workflows/release.yml` turns it into a `.dmg`, an Inno Setup `.exe` (`packaging/swiftfit.iss`) and an AppImage (`packaging/build-appimage.sh`). On a `v*` tag it stamps the version into `backend/app/version.py` (the single source), smoke-tests each built app (`packaging/smoke_test.py`) and publishes the release only if all four pass.
- `app/services/updates.py` + `app/api/app_info.py`: the update notice. Reads GitHub's latest release (cached 6h, failures quiet), compared with `app/version.py`; off via Settings or `SWIFTFIT_UPDATE_CHECK=0`. The app never replaces itself: builds are unsigned.

## Tests

- `backend/tests/`: pytest on SQLite. `conftest.py` stubs the startup runtime and treats AI as configured unless a test asks otherwise (`ai_not_ready`, `real_ai_ready`).
- `frontend/**/__tests__/`: vitest with jsdom.

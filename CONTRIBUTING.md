# Contributing

Thanks for helping. Bug reports, fixes and improvements are all welcome.

## Layout

```
backend/     FastAPI app, the tailoring pipeline, SQLite storage, the MCP server, the launcher
frontend/    Next.js app, built as static files that the backend serves
packaging/   desktop builds (PyInstaller, Inno Setup, AppImage) and icons
docs/        architecture notes
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how the pieces fit.

## Setup

You need [uv](https://docs.astral.sh/uv/) and Node.js 22.

```sh
cd backend && uv sync          # Python 3.12 and dependencies
cd ../frontend && npm ci
```

## Running while you work

Run the API and the UI dev server side by side:

```sh
# terminal 1
cd backend && SWIFTFIT_DATA_DIR=./data uv run uvicorn app.main:app --reload --port 8000

# terminal 2
cd frontend && npm run dev     # http://localhost:3000, forwards /api to :8000
```

To run it the way users do (one process, built UI):

```sh
cd frontend && npm run build && cd ../backend && uv run swiftfit
```

## Checks

All of these run in CI and should pass before you open a pull request:

```sh
cd backend && uv run pytest -q
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
```

If you change an API route, regenerate the frontend's types with `npm run api:types` in `frontend/` and commit the result.

If you change a database model, add a migration:

```sh
cd backend && uv run alembic revision --autogenerate -m "what changed"
```

Review the generated file, then run `uv run pytest tests/test_migrations.py`, which checks that a fresh database built from migrations matches the models.

## Guidelines

- Keep it local-first. No telemetry, no calls to services other than the user's chosen AI provider and links the user pastes.
- Never let the tailoring pipeline invent facts. Every claim in a tailored resume must come from the user's own resume or their answers.
- Keep tests with the code they cover, and delete tests together with the feature they test.
- Write user-facing text plainly: say what happened and what to do next.

## Licence

By contributing you agree that your contribution is licensed under the [AGPL-3.0-or-later](LICENSE), the same licence as the project.

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Bankclaw is a personal-finance dashboard forked from Statement Sensei. It parses bank statement PDFs with the [`monopoly-core`](https://github.com/benjamin-awd/monopoly) library, categorises the transactions and stores them in MongoDB. A FastAPI backend (`webapp/api.py`) serves the React dashboard in `dashboard/`. The upstream Streamlit and Tauri desktop apps were removed on 2026-12-07.

## Commands

```bash
# Start dev server
./start.sh
# or manually:
uv venv && uv sync --group dev
uv run uvicorn webapp.api:app --host 127.0.0.1 --port 8501

# Run all tests
uv run pytest .

# Run a single test file
uv run pytest tests/test_categorizer.py

# Run a single test
uv run pytest tests/test_categorizer.py::test_name

# Dashboard JS tests + JSX syntax check. `npm install` once (dev-only react/react-dom/esbuild; the app itself loads React from a CDN).
# page-goals.render.test.js actually renders the goals components in node — source-regex tests cannot fail on runtime errors.
npm install
for f in dashboard/app/*.test.js; do node --test "$f"; done
npx esbuild dashboard/app/*.jsx --loader:.jsx=jsx --outdir=/tmp/jsxcheck

# Lint / format
uv run ruff check .
uv run ruff format .
uv run isort .

# Docker (app + MongoDB)
docker compose up
# Local MongoDB only (for running the app against a local DB; tests mock the DB)
docker compose up -d mongo
```

System dependencies required: `poppler`, `ocrmypdf` (via `brew install poppler ocrmypdf` or `apt-get`).

## Architecture

### Web App (`webapp/`)

Flat module layout — no deep package hierarchy:

- `api.py` — FastAPI routes (auth, transactions, categories, portfolio, import); also serves the dashboard
- `processing.py` — PDF parsing: `process_pdf()`; `revolut.py` parses Revolut statements
- `cash_flow.py` — the one rule for what counts as income and spending (mirrors `cashFlowOf` in `dashboard/app/data.js`)
- `models.py` — Dataclass models: `ProcessedFile`, `TransactionMetadata`, `CategorizedTransaction`
- `auth.py` — HMAC-SHA256 JWT-like tokens and password hashing
- `repository.py` — MongoDB batch upserts for transactions, category memory, custom categories
- `user_repository.py` — User profile management
- `db.py` — Lazy MongoClient singleton
- `categorizer.py` — AI transaction categorization (Jev) with MongoDB-backed, per-merchant memory
- `category_definitions.py` — Category name mappings

### Data Flow

1. User uploads PDF to `POST /api/import` → `process_pdf()` detects the bank via Monopoly's `BankDetector` (Revolut is tried first)
2. Falls back to `GenericBank` if unrecognized (user sees a warning)
3. Pipeline extracts transactions; balance rows are dropped; OCR applied if PDF has no text layer
4. Categorization: category memory by merchant first, then AI via `categorizer.py`
5. MongoDB save with duplicate-safe upserts (unique index: user_email + date + description + amount + bank + seq)

### Testing (`tests/`)

- `unit/` — Function-level tests with `unittest.mock`
- `integration/` — Repository/DB-level tests
- `e2e/` — User story spec tests
- `fixtures/` — Real PDF and CSV files for parsing tests

Always check existing test structure and patterns before creating new tests.

## Key Constraints

- **No Windows support** — upstream `pdftotext` build issues
- **Stateless by default** — MongoDB features are optional (enabled via env vars)
- **PDF_PASSWORDS** env var accepts a JSON array: `'["pass1", "pass2"]'`

## Code Style

- Line length: 120 characters
- Formatter: `ruff-format` (black-compatible)
- Linter: `ruff` + `pylint`
- Imports: `isort` with black profile
- Naming: `snake_case` functions/variables, `PascalCase` classes
- Pre-commit hooks enforce formatting automatically (run `pre-commit install`)

## Agent Working Rules

1. Before writing code, describe the solution and wait for approval. Ask clarifying questions if requirements are unclear.
2. If a task requires modifying 3+ files, stop and break it into smaller tasks first.
3. After writing code, list potential issues and suggest test cases.
4. When finding a bug, write a failing test first, then iterate until it passes.
5. If a task requires database schema changes (stored procedures, migrations), stop and ask the user before proceeding.
6. The backend may return data as `logs` or `crmlogs` — use the correct property, no fallbacks.

## Skill routing

When the user's request matches an available skill, ALWAYS invoke it using the Skill
tool as your FIRST action. Do NOT answer directly, do NOT use other tools first.
The skill has specialized workflows that produce better results than ad-hoc answers.

Key routing rules:
- Product ideas, "is this worth building", brainstorming → invoke office-hours
- Bugs, errors, "why is this broken", 500 errors → invoke investigate
- Ship, deploy, push, create PR → invoke ship
- QA, test the site, find bugs → invoke qa
- Code review, check my diff → invoke review
- Update docs after shipping → invoke document-release
- Weekly retro → invoke retro
- Design system, brand → invoke design-consultation
- Visual audit, design polish → invoke design-review
- Architecture review → invoke plan-eng-review
- Save progress, checkpoint, resume → invoke checkpoint
- Code quality, health check → invoke health

## Agent skills

### Issue tracker

GitHub Issues at `starbadboy/bankclaw`, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default canonical labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `CONTEXT.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

## Lessons (same mistake twice → recorded here)

- Don't judge test results through grep pipelines (`grep -c`, `grep -qv` chains misread counts and inverted matches); use the test runner's exit code or read its summary lines directly. (2026-08-24)
- JS date math has bitten twice (month-end rollover in `new Date(y, m-N, d)`; UTC-midnight shift when round-tripping "YYYY-MM-DD" through `new Date()` + `getDate()`). Rules: bucket by parsing the ISO string directly, clamp day arithmetic at month boundaries, and run date-heavy suites under `TZ=America/New_York` as well as local. (2026-08-25)
- `uv run pytest .` exceeds 2 minutes (tests/e2e is slow/network-bound); for the fast loop run `uv run pytest tests/integration tests/unit tests/test_*.py`. Suite is also ordering-sensitive: `tests/test_portfolio_api.py` stubs `sys.modules["pandas"/"streamlit"]` at module level and poisons later imports when collected first. (2026-08-24)
- Blocking I/O (HTTP clients, PDF parsing, market feeds) inside an `async def` FastAPI route stalls the single uvicorn worker for everyone; wrap it in `await asyncio.to_thread(...)` the way the import route already does. Caught by review on the market-history route after the pattern already existed in `api.py`. (2026-08-25)
- Never `importlib.reload()` a module inside a `patch()` of one of its names: the reload re-binds the real object behind the patch. `tests/test_db.py` did this with `webapp.db.MongoClient`, created a real `localhost:27017` client and left it in the `_client` singleton — 17 unrelated tests then each burned a 30 s `ServerSelectionTimeoutError` (looked like "the suite needs Mongo"; it didn't). Reset singletons with `monkeypatch.setattr(module, "_client", None)` instead. (2026-08-25)
- Map only your own exception types to client-facing HTTP statuses/messages. Broad stdlib catches leak or mislabel: `KeyError` is a `LookupError` (market-history route echoed internal keys as 502 detail), `json.JSONDecodeError` is a `ValueError` (goal-suggestions route reported a malformed model reply as "API key not configured" 503). Define `XxxError` in the module and catch that; everything else is a generic 502 with a logged warning. Caught by review twice on 2026-08-25/26.
- Record plan departures at the commit that makes them (extra field, extra cache-buster bump, moved hint), not at review time. Both goals runs (2026-08-26) had the Spec axis discover unrecorded departures — the fix is a one-line Progress Log note per commit, cheaper than a review finding. Also: never build a plan.md edit from a chained `str.replace` you have not printed — one misfired expression duplicated the whole document.
- After a fix pass, re-exercise every changed view and every branch of it (each goal kind, each state), not the subset you happen to remember — fix #1 of the goal-form redesign crashed the debt path while the two kinds I re-checked were fine; the fix-pass verifier caught it, the UI loop should have. (2026-08-26)
- Plan evidence records stable facts only: commit SHAs, test counts, screenshot names. Never narrate values a later commit changes (cache-buster numbers drifted four times in one session and became a review finding). (2026-08-26)
- Dashboard cache-busting is automatic: `index.html` uses `?v=__V__` and `webapp/dashboard_assets.py` injects a version from the newest file mtime under `dashboard/`. Do not hand-bump `?v=N`. Static files are read from disk per request, but the *Python* side is served by a uvicorn process without `--reload` when started by hand — restart it after backend edits. (2026-08-26)
